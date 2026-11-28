# Upstream: EvoScientist/EvoSkills

| Field | Value |
|---|---|
| Project | EvoSkills — installable skill and knowledge packs for EvoScientist |
| Repository | https://github.com/EvoScientist/EvoSkills |
| Commit | `85ad685d1df5ed1d7fe641564d04bb8a3dec8f28` |
| Commit date | 2026-11-13T17:25:42Z ("fix(paper-navigator): use workspace pools and normalize empty TLDRs (#69)") |
| Retrieved | 2026-11-27 (shallow clone, `git clone --depth 1`) |
| License | Apache-2.0 — verified from the repository's `LICENSE` file at this commit (sha256 `eae7b5b1f14c471f27d7f3d8cc5d26b154966910b761241fab8ad11fc6f637a5`, "Copyright 2026 EvoScientist"); GitHub reports `apache-2.0`; the README's License section says Apache License 2.0. No ported skill carries a different license or a third-party attribution. |
| NOTICE | none — the repository has no NOTICE file at this commit |
| Port method | direct port of skill content (Markdown), adapted — plan D1′ "研究类 Skill", M1a (Elo ranking itself is M2, plan §5.3.1) |
| Related | the EvoScientist agent itself (https://github.com/EvoScientist/EvoScientist, Apache-2.0) was not used; its AutoSkills is a later reference rebuild (M2) |

## Files ported (sha256 of the upstream file at the commit above)

| Upstream path | sha256 | Orange path (under `content/skills/`) |
|---|---|---|
| `LICENSE` | `eae7b5b1f14c471f27d7f3d8cc5d26b154966910b761241fab8ad11fc6f637a5` | `third_party/EvoSkills/LICENSE` and `<skill>/LICENSE.txt` in each ported skill (verbatim) |
| `skills/research-ideation/SKILL.md` | `3813e5b602e7123a31d834fd9df55e5144e6e19e8bf686240e38d70561646db9` | `idea-tournament/SKILL.md` |
| `skills/research-ideation/references/elo-ranking-guide.md` | `795034795d953ffec8b67572dfecc7097374b58c3298d23aabfcb3023177a71c` | `idea-tournament/references/pairwise-ranking.md` |
| `skills/experiment-pipeline/SKILL.md` | `88e68f4c1334ad05b7d42b957ba30bc82d899c2327799ad55660300bce89b125` | `experiment-stages/SKILL.md` |
| `skills/experiment-pipeline/references/attempt-budget-guide.md` | `79e3d29646b3f55243918e2898be0c8762f85f0e7900697935dd99fcf94c2050` | `experiment-stages/references/attempt-budgets.md` |
| `skills/paper-writing/SKILL.md` | `b1957cdefc155d6eb702049d8baa2209925af463f9529bb60a8f46b90308a134` | `paper-drafting/SKILL.md` |
| `skills/paper-review/SKILL.md` | `73b01c2ba9a8069c5df561c8b128a3be3b29a83033084d5f3ec18970b79972e5` | `adversarial-self-review/SKILL.md` |
| `skills/paper-review/references/counterintuitive-review.md` | `d2691f5942a19b8d6156ede7b429266ffe90a0cbd420fdbbed1f40d2f86674d1` | `adversarial-self-review/references/counterintuitive-review.md` |
| `skills/paper-rebuttal/SKILL.md` | `f2b9db1b48ca0e08b3f2eed62fbef11a3d8bb133f5a0419a4752f09b77e1f7fe` | `rebuttal-planning/SKILL.md` |
| `skills/paper-rebuttal/references/rebuttal-tactics.md` | `3eadddb105560be3687d02997cdbb62a6c8a6ba1525756cdbd8071e4c2ee4c85` | `rebuttal-planning/references/rebuttal-tactics.md` |

Each ported skill also has an Orange-authored `references/zh-CN.md` (Chinese notes; plan §5.8: one
`SKILL.md` with a bilingual description, language-specific notes under `references/`).

Every ported `SKILL.md` records its origin in the front matter
(`metadata.orange.source: "EvoSkills@<commit>"`, `metadata.orange.upstream-path`) and keeps an
attribution header at the top of the body; the adapted reference files carry the same header.

## Updating

Re-clone at a newer commit, diff the upstream files in the table against the hashes above, port the
relevant changes by hand, bump `metadata.orange.version` of the affected skills, update this file and
append to `CHANGES.md`, then regenerate the builtin manifest
(`uv run python -m orange_core.skills.manifest`). Never track `main`.
