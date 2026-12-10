# Porting record — PaperSpine (not ported)

| | |
|---|---|
| Source | PaperSpine, https://github.com/WUBING2023/PaperSpine |
| Upstream commit | `8b1062c17ddf0f536be66fe2eb33c21d954a1d3a` (2026-11-30), checked 2026-12-04 |
| License | MIT, verified from the repository's `LICENSE` file at the commit ("Copyright (c) 2026 PaperSpine contributors", sha256 `e89308aa6fe435bd6c8967ed865c613732888329176cc4c6fb020825812bec2d`) |
| Plan | §5.8 builtin skill seeds ("PaperSpine：先做许可证核查再移植"), D11c |
| Decision | **not ported** — nothing copied, so there is no `third_party/` record |

## Why not

- Every PaperSpine skill (intake, research, build, rewrite, citation, LaTeX, translate, audit, UI,
  update) ships scripts or drives external tools; Orange's builtin skills stay script-free, and the
  steps duplicate Orange's writing pipeline (outline confirmation, ledger numbers, citation gate, safe
  build, self-check), which decides what is written in code.
- Its `humanize` module rewrites text to lower AI-detection rates. Plan D11c (option A) excludes this:
  Orange records AI use and discloses it, and never rewrites text to evade detection.

The licence allows a later port of individual ideas (for example the audit checklist) if the writing
pipeline needs them; check the licence again at the new commit before doing so.
