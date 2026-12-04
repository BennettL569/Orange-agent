# Porting note — AutoResearchClaw collaboration modes, SmartPause, PIVOT / REFINE

| | |
|---|---|
| Source | AutoResearchClaw, https://github.com/aiming-lab/AutoResearchClaw (Python package `researchclaw/`) |
| Upstream commit | `be4ba4755bf1b52220f25e13b2293b5956590070` (2026-08-19, the last push to `main`), retrieved 2026-12-04 |
| License | MIT, verified from the repository's `LICENSE` file at that commit ("Copyright (c) 2026 Aiming Lab") and the GitHub license API (`spdx_id: MIT`); no NOTICE file |
| Plan | D1′ row "6 种人机协作模式、SmartPause、PIVOT/REFINE 决策" → "直接移植（证据只有补漏清单里的一条记录……移植前先核实）", M1a/M1b |
| Method | **reference rebuild — no code copied.** The licence would allow a direct port; the design was read and mapped onto controls Orange already has (table below). No file of `researchclaw/` is used, so there is no `third_party/AutoResearchClaw/` folder. |
| Files read | `docs/HITL_GUIDE.md`, `researchclaw/hitl/{smart_pause,presets,config,intervention,collaboration}.py` |

## What upstream does

AutoResearchClaw runs a fixed 23-stage pipeline (topic → literature → hypotheses → experiment design
→ code → experiment runs → result analysis → research decision → paper → review → export). Its
human-in-the-loop layer (`researchclaw/hitl/`, guide `docs/HITL_GUIDE.md`) offers seven intervention
modes — the plan counted six; `custom` is the seventh:

| Upstream mode | Flag | Pauses at |
|---|---|---|
| full auto | `--auto-approve` | never |
| gate only | `--mode gate-only` | 3 gate stages (5, 9, 20) |
| checkpoint | `--mode checkpoint` | the end of each of 8 phases |
| co-pilot | `--mode co-pilot` | critical stages + SmartPause triggers |
| step by step | `--mode step-by-step` | after every stage |
| express | `--mode express` | the 3 most critical gates |
| custom | `--mode custom` | per-stage policies in the config |

**SmartPause** (`smart_pause.py`) pauses in co-pilot mode when a weighted confidence falls below 0.7:
quality score 0.30, the LLM's self-assessed confidence 0.25, novelty risk 0.15, the stage's historical
rejection rate 0.10, stage criticality 0.20 (a fixed table per stage). "Intervention learning" lowers or
raises pauses from the user's past approvals. **PIVOT / REFINE / PROCEED** is stage 15
`RESEARCH_DECISION`, taken after stage 14 `RESULT_ANALYSIS` of the experiment runs. The guide also
describes a claim verifier, cost-budget pauses at 50 / 80 / 100 %, escalation (terminal → Slack →
e-mail → auto-abort) and stage hooks that run shell scripts.

## Decision

Orange keeps its own, code-decided human-in-the-loop design (plan §5.6, R6) and maps the upstream
modes onto existing settings. Nothing new is added for this item.

| Upstream idea | Orange equivalent | Where |
|---|---|---|
| full auto | `[points] verify_mode = "auto"`, `ask_policy = "balanced"` (only gaps the code rule calls blocking stop a point; wording / ordering / default-parameter gaps become non-blocking questions or sourced assumptions), permission mode `accept_edits` or `bypass` with `approvals_reviewer = "auto_review"` for the chat; budget caps still stop work | `orange.toml` `[points]`, `[permissions]`, `[budget]` |
| gate only / express | `verify_mode = "manual"` (a person queues every verification) plus the gates Orange always keeps: blocking questions in the inbox, the writing job's outline confirmation, the citation gate, budget pauses | `[points]`, inbox, `docs/dev/WRITING.md` |
| checkpoint | the exploration loop's round verdicts `done / continue / blocked / paused / wait` and its report after every window; jobs can be paused and resumed at any time | `docs/dev/EXPLORE-PIPELINE.md` §2, `orange explore pause / resume` |
| co-pilot / step by step | `ask_policy = "strict"` (every gap becomes a blocking question), permission mode `default` (the chat asks before editing a card or starting paid work) or `read_only` | `[points]`, `[permissions]` |
| custom (per-stage policies) | per-action and per-resource `allow / ask / deny` rules | `[permissions]`, `docs/dev/PRIVACY.md` |
| cost-budget pauses | `[budget]` limits per project, exploration window and point; a job pauses at its cap | `docs/dev/ARCHITECTURE.md` §6 |
| detached operation (file polling) | durable jobs wait for the inbox answer (`DBOS.recv`), across restarts | ARCHITECTURE §6 |

Not adopted, and why:

- **SmartPause's trigger.** It lets the model's self-assessed confidence decide whether to stop and
  ask. Orange's rule (plan §5.6, R6) is that *code* decides whether a gap blocks — from the question
  category, `ask_policy` and the basis of an assumption — never an agent. Quality, novelty and
  criticality signals already exist as rubric scores and the judge panel's verdicts, which decide what
  is verified next, not whether to ask.
- **Intervention learning** (adapting pauses to past approvals): an implicit, drifting policy; Orange's
  settings stay explicit and auditable.
- **PIVOT / REFINE / PROCEED.** It follows experiment-result analysis; Orange dropped the experiment
  executor (ARCHITECTURE §0), so the decision has nothing to act on. At round level the exploration
  loop's verdicts (`continue`, `done`, `blocked`) and the per-point lifecycle (rescore, archive, select)
  already cover "refine or stop".
- **Escalation to Slack / e-mail and stage hooks** — outside Orange's privacy baseline (no outgoing
  notifications, no user scripts run by the agent).
- **The four-layer claim / citation verifier** — out of scope of this item; Orange's citation gate and
  reference checks (`orange_core.literature`, `docs/dev/WRITING.md`) cover verification of cited works.
- **The skills in `.claude/skills/`** (nine at `be4ba47`: `a-evolve`, `biology-biopython`,
  `chemistry-rdkit`, `hypothesis-formulation`, `literature-search`, `researchclaw`,
  `scientific-visualization`, `scientific-writing`, `statistical-reporting`) — checked as builtin skill
  seeds (plan §5.8) and not ported: several share their subject and name with K-Dense skills
  (`biopython`, `rdkit`, `scientific-visualization`, `scientific-writing`) without a per-skill
  provenance record, so their origin and licence cannot be confirmed file by file; the rest drive
  AutoResearchClaw's own pipeline and CLI. Orange ported the K-Dense original it needed directly
  instead ([k-dense-scientific-agent-skills.md](k-dense-scientific-agent-skills.md)).

## Tests

Nothing was ported, so no upstream tests apply. The mapped behaviour is covered by Orange's own tests
of the blocking rule (`packages/orange-core/tests/questions/`), sourced assumptions
(`packages/orange-core/tests/explore/test_card_assumptions.py`) and permissions
(`packages/orange-capabilities/tests/test_permissions.py`).
