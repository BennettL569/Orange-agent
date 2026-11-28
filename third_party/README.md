# third_party

Material ported from other projects (plan D1′ / D2). One folder per upstream project, each with:

- `LICENSE` — the upstream license, verbatim (plus `NOTICE` when upstream has one);
- `UPSTREAM.md` — repository URL, pinned commit, retrieval date, license verification, files used
  (with sha256) and where they ended up in Orange;
- `CHANGES.md` — what Orange changed (Apache-2.0 §4(b) notice of modifications).

| Folder | Upstream | License | Ported into |
|---|---|---|---|
| `EvoSkills/` | https://github.com/EvoScientist/EvoSkills @ `85ad685` | Apache-2.0 | `content/skills/{idea-tournament,experiment-stages,paper-drafting,adversarial-self-review,rebuttal-planning}/` |
| `AI-Scientist-v3/` | https://github.com/SakanaAI/AI-Scientist-v3 @ `f8ae47d` | Apache-2.0 | `schemas/third_party/ai-scientist-v3/` |

Index of all ports (including reference rebuilds that copied no code), license rules and the porting
procedure: `docs/porting/README.md`. Ruff skips this folder (`extend-exclude` in the root
`pyproject.toml`).
