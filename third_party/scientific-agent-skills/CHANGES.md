# Changes made by Orange to material from K-Dense-AI/scientific-agent-skills

Upstream commit: `4c84072e38c381581b8217a314211d24cc20a4d3` (see `UPSTREAM.md`). License: MIT. Each modified file says at its top
that it was modified.

## 2026-12-04 — initial port of `scientific-critical-thinking` as `claim-appraisal`

- **Renamed** `scientific-critical-thinking` → `claim-appraisal` (no collision with upstream when a
  user installs the K-Dense skills too).
- **Front matter** rewritten for Orange (plan §5.8): bilingual `description` (≤ 1024 characters);
  `license` names the upstream and `LICENSE.txt`; upstream `allowed-tools`, `compatibility` and
  `metadata` (version, last-reviewed, skill-author) removed; `metadata.orange.stage: verify`,
  `min-version`, `version`, `source: "scientific-agent-skills@<commit>"` and `upstream-path` added.
- **Attribution header** and `LICENSE.txt` (verbatim upstream MIT license) added.
- **"Orange rules" section** added, overriding the upstream text: appraise only material retrieved in
  the session or the user's own papers; no invented numbers; the critique never changes scores or
  status; ask when a missing detail decides the verdict; no code, installs, figures or files.
- **Appraisal workflow rewritten** for CS, AI and computational engineering (task, data and split,
  baseline, metric, setting; independent unit = run / dataset / task; leakage, tuning on the test set,
  unequal compute) instead of the clinical PICO framing; the step "choose the right appraisal
  framework" (GRADE, risk-of-bias tools) was folded into "look across sources".
- **Removed**: "Visual Aids (Optional)" (it called the `scientific-schematics` skill, a Python script
  and the OpenRouter API — Orange skills run no scripts and send nothing out); "Apply risk-of-bias
  tools to the right unit" (RoB 2, ROBINS-I, QUADAS: clinical tools); "Citing Scientific Agent Skills"
  (it told the agent to fetch arXiv and add a reference to the user's manuscript — Orange adds no
  reference a literature tool did not return; the citation request is recorded in `UPSTREAM.md` and
  the porting note); the "Overview" paragraph about GRADE and Cochrane.
- **Kept with light edits**: "When to Use" (rewritten for research points), "Core Capabilities"
  (now pointing to the four references that ship), "Application Guidelines" (general approach, how to
  structure a critique, when uncertain), "Remember".
- **References**: `common_biases.md`, `logical_fallacies.md`, `statistical_pitfalls.md` and
  `experimental_design.md` copied as `references/common-biases.md`, `logical-fallacies.md`,
  `statistical-pitfalls.md` and `experimental-design.md` with an attribution header; the one link to
  the not-included `review_sources.md` was replaced by a sentence naming it. Text otherwise unchanged.
  `core_capabilities.md`, `scientific_method.md`, `evidence_hierarchy.md` and `review_sources.md` were
  not ported (reasons in `UPSTREAM.md`).
- An Orange-authored `references/zh-CN.md` was added.
