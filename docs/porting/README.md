# Porting from other agents — index

Plan reference: D1′ "移植与参考重构清单" in `docs/Orange-规划-v0.3.md`. This folder holds one porting
note per project plus this index. Code or text copied from another project lives under
`third_party/<project>/` (license, upstream record, change log) and, where it ships with Orange,
next to the Orange file that uses it.

## License rules (plan D1′)

| Source license | Allowed | Requirements |
|---|---|---|
| MIT / BSD / Apache-2.0 | **direct port**: copy and modify freely | keep the original LICENSE; for Apache projects also keep NOTICE (if any) and state the changes; store under `third_party/<project>/`; record the upstream commit |
| GPL / AGPL | **reference rebuild** only | no code copied (Orange's dependencies stay Apache-compatible, D12) |
| no LICENSE, RAIL-style, CC BY-NC, proprietary | **ideas only** | write a spec from public documentation, then implement independently; no code or text pasted |

TypeScript / Rust backend logic must be translated to Python, so even a permissive license gives a
**reference rebuild** in practice; front-end React / TS components may be copied directly into
Orange Web.

## Porting procedure

1. Write a one-page porting note in this folder: source, license (verified from the repository's own
   LICENSE file, not from a README or an index), upstream commit, what is taken, what is not.
2. Copy the upstream LICENSE (and NOTICE, if the project has one) to `third_party/<project>/`; record
   URL, commit, date and ported files (with sha256) in `third_party/<project>/UPSTREAM.md`.
3. Record every modification in `third_party/<project>/CHANGES.md` (Apache-2.0 §4(b)); modified files
   also say so at their top. Material that ships inside the orange-core wheel (anything under
   `content/`, and package data such as `orange_core/pdftext/data/mapping-resources-pdf/`) carries its own
   copy of the license, because `third_party/` is not packaged.
4. Port the upstream tests with the code (translate TS tests to Python); when only contracts or text
   are ported, translate the applicable test cases.
5. Before merging: license check and the regression evaluation of plan §5.14. After changing a builtin
   skill, regenerate `content/skills/SHA256SUMS.json` (`uv run python -m orange_core.skills.manifest`).

## Index

Methods: **direct port** (code / text / schema copied and adapted, upstream license kept),
**reference rebuild — no code copied** (design understood and re-implemented), **ideas only**.

### Done

| Orange item | Source | License (verified) | Method | Milestone | Where | Note |
|---|---|---|---|---|---|---|
| Research skills: `idea-tournament`, `experiment-stages`, `paper-drafting`, `adversarial-self-review`, `rebuttal-planning` | EvoSkills (EvoScientist/EvoSkills @ `85ad685`) | Apache-2.0 (LICENSE file checked; no NOTICE) | direct port of skill text, adapted | M1a (Elo ranking itself M2) | `content/skills/<name>/`, `third_party/EvoSkills/` | [evoskills.md](evoskills.md) |
| Research skills `research-brainstorming`, `creative-research-thinking` (stage `explore`) | Orchestra Research AI-Research-SKILLs (Orchestra-Research/AI-Research-SKILLs @ `773a529`) | MIT (LICENSE file at the commit checked 2026-12-04; no NOTICE) | direct port of skill text, adapted | M1a | `content/skills/<name>/`, `third_party/AI-Research-SKILLs/` | [orchestra-ai-research-skills.md](orchestra-ai-research-skills.md) |
| Research skill `claim-appraisal` (stage `verify`; SKILL.md + four reference files) | K-Dense Scientific Agent Skills (K-Dense-AI/scientific-agent-skills @ `4c84072`) | MIT (LICENSE.md at the commit checked 2026-12-04; no NOTICE) | direct port of skill text, adapted | M1a | `content/skills/claim-appraisal/`, `third_party/scientific-agent-skills/` | [k-dense-scientific-agent-skills.md](k-dense-scientific-agent-skills.md) |
| CID → Unicode tables of the Adobe character collections (Adobe-GB1, -CNS1, -Japan1, -Korea1, -KR), to read CID fonts without `/ToUnicode` (Fandol) | Adobe mapping-resources-pdf (adobe-type-tools/mapping-resources-pdf @ `a709991`, tag `20190401`, the files TeX Live ships) | BSD-3-Clause (LICENSE.txt checked; no NOTICE) | direct port of data: `pdf2unicode/*-UCS2` converted to compact tables by `scripts/build_cid_tables.py`, mappings unchanged | M1a (review stage, knowledge-base ingestion) | `packages/orange-core/src/orange_core/pdftext/data/mapping-resources-pdf/`, `third_party/mapping-resources-pdf/` | [mapping-resources-pdf.md](mapping-resources-pdf.md) |
| Contract schemas: `idea_bundle`, `target_rubrics`, `evaluation_evidence`, `claims_grounding`, `paper_review`, venue YAML | Sakana AI-Scientist-v3 (SakanaAI/AI-Scientist-v3 @ `f8ae47d`) | Apache-2.0 (LICENSE file checked; no NOTICE) | direct port of schemas (one verbatim, five restated from Python as JSON Schema); no code | M1a | `schemas/third_party/ai-scientist-v3/`, `third_party/AI-Scientist-v3/` | [ai-scientist-v3.md](ai-scientist-v3.md) |
| GB/T 7714-2015 citation styles (numeric, author-date) for the Word export | Citation Style Language styles (citation-style-language/styles @ `9944257`) | CC BY-SA 3.0 Unported (the repository's README and each style's `<rights>`) | direct port of data: two files copied byte for byte and renamed | M2 | `content/csl/`, `third_party/csl-styles/` | [csl-styles.md](csl-styles.md) |
| The font of the charts that Orange draws: the 95 ASCII characters of TeX Gyre Heros Regular 2.004, under a new name | TeX Gyre (GUST e-foundry), the file of TeX Live; no repository, so its SHA-256 takes the place of a commit | GUST Font License = LPPL 1.3c or later (GUST-FONT-LICENSE.txt checked) | direct port of data: subset made by `scripts/build_chart_font.py`, shapes and widths unchanged | M2 (charts) | `content/fonts/` | [NOTICE.md](../../content/fonts/NOTICE.md) |
| Long-running round verdicts `done / continue / blocked / paused / wait`, ≤ 50 rounds, stop after idle rounds | OpenCode `/goal` (anomalyco/opencode, formerly sst/opencode) | MIT (GitHub license API and LICENSE file checked 2026-11-27) | **reference rebuild — no code copied** | M1a | `packages/orange-core/src/orange_core/explore/pipelines.py`, `docs/dev/EXPLORE-PIPELINE.md` §2 | — |
| Three-layer funnel (explorers → screen / scoring → verification), findings memory, UCB top-k selection (`composite/100 + c·sqrt(ln(R+1)/(1+rounds_considered))`) | DeepScientist (ResearAI/DeepScientist) | Apache-2.0 (GitHub license API and LICENSE file checked 2026-11-27) | **reference rebuild — no code copied** | M1a | `orange_core/explore/pipelines.py` (`ucb_score`), `orange_core/config.py` (`exploration_c`), `docs/dev/EXPLORE-PIPELINE.md` §2 | — |
| Typed "needs user input" return instead of output; background runs never ask interactively, the affected point waits | DeerFlow 2.x `needs_user_input` / RunInteractionPolicy (bytedance/deer-flow) | MIT (GitHub license API and LICENSE file checked 2026-11-27; per plan, DeerFlow's harness depends on Elastic-2.0 components, which are not used) | **reference rebuild — no code copied** | M1a | `orange_core/runtime_api.py` (`NeedsInput`, `allow_needs_input`), ARCHITECTURE §5–§6 | — |
| Web chat: SSE event rendering, ask-user / human-in-the-loop cards | AgentScope `examples/web_ui` (agentscope-ai/agentscope) | Apache-2.0 (GitHub license API and LICENSE file checked 2026-11-27) | **reference rebuild — no code copied** (the plan allows copying components; none were copied) | M1a | `web/app/src/pages/ChatPage.tsx`, `web/app/src/pages/InboxPage.tsx`, `web/sdk/src/sse.ts` | — |
| Auto / manual verification switch with triage | Hermes Kanban (NousResearch/hermes-agent) | MIT (GitHub license API and LICENSE file checked 2026-11-27) | **reference rebuild — no code copied** (interaction only, not the storage design) | M1a | `orange_core/config.py` (`verify_mode: auto | manual`), plan §5.2 | — |
| DOI cross-check ("a DOI passes only if 2 of Crossref / OpenAlex / Semantic Scholar find it") | OpenDraft | MIT per plan (not checked: no code or text was read) | **decision — rule not adopted literally**: replaced by registry confirmation (Crossref / doi.org / DataCite), so Semantic Scholar is not needed; the design idea only, no code read | M1b (done in M1) | `orange_core/literature/service.py` (`_confirm_doi`, `[literature] doi_cross_check`) | `docs/dev/LITERATURE.md` §8 |
| Literature connectors: Europe PMC (PubMed), OpenReview, OpenCitations, DataCite, Semantic Scholar (opt-in), Unpaywall | OpenScience (planned source) | Apache-2.0 per plan (not used) | **not ported — written independently** from each service's public API documentation and live probes (`docs/dev/api-notes/literature-and-data-sources.md`); no OpenScience code was read | M1a/M1b | `orange_core/literature/sources/` | `docs/dev/LITERATURE.md` |
| Permission modes `default / accept_edits / read_only / bypass` (AgentScope's DEFAULT / ACCEPT_EDITS / EXPLORE / BYPASS; `read_only` renamed because "explore" already means Orange's exploration jobs), per-tool and per-resource `allow / ask / deny` rules (deny > ask > allow, fail closed), per-call approval in the chat, `approvals_reviewer = auto_review` (an `approval_reviewer` model answers approval requests; falls back to the user) | AgentScope (agentscope-ai/agentscope), Codex CLI (openai/codex), OpenCode permissions (anomalyco/opencode) | Apache-2.0 / Apache-2.0 / MIT (GitHub license API and LICENSE file checked 2026-12-04) | **reference rebuild — no code copied** | M1a | `orange_core/config.py` (`[permissions]`), `orange_capabilities/permissions.py`, `orange_runtime/tools.py`, `orange_server/approvals.py`, `docs/dev/PRIVACY.md` | — |
| Job contracts: acceptance criteria per job kind, verification receipts (`job.receipt_recorded`), delegation ledger (`delegation.via`), machine-wide capacity controller (`[jobs] max_running`); leases, retries and restart recovery stay with DBOS | DeerFlow 2.x `batch_task` (bytedance/deer-flow) | MIT (GitHub license API and LICENSE file checked 2026-12-04) | **reference rebuild — no code or schema copied** | M1a | `orange_core/explore/acceptance.py`, `orange_core/explore/jobs.py`, `orange_server/jobs/`, ARCHITECTURE §6 | — |
| Collaboration modes and SmartPause mapped onto Orange's existing controls (`verify_mode`, `ask_policy`, permission modes, inbox, budget pauses); SmartPause's self-confidence trigger and PIVOT / REFINE not adopted | AutoResearchClaw (aiming-lab/AutoResearchClaw @ `be4ba47`) | MIT (LICENSE file at the commit and GitHub license API checked 2026-12-04) | **reference rebuild — no code copied** (mapping only) | M1a | `docs/porting/autoresearchclaw.md`, user guides ("collaboration styles") | [autoresearchclaw.md](autoresearchclaw.md) |

The licenses of the five reference rebuilds were checked on 2026-11-27 against each repository's
`LICENSE` file and the GitHub license API; all match the plan. Because no code or text was copied, the
license does not constrain these items; check it again at the pinned commit before any future direct
port. A grep of `web/app/src`, `web/sdk/src` and `packages/*/src` for upstream names and copied
license headers found none. Also checked the same day: SakanaAI/AI-Scientist and AI-Scientist-v2 are
"Other" on GitHub (The AI Scientist Source Code License, RAIL-based → ideas only), EvoScientist/EvoScientist
is Apache-2.0.

The licenses of the reference rebuilds added on 2026-12-04 (AgentScope, Codex CLI, OpenCode, DeerFlow,
AutoResearchClaw) were checked the same way that day; none of their code, schemas or text was copied.

Builtin skill seeds (plan §5.8 "K-Dense / Orchestra / AutoResearchClaw / PaperSpine：先做许可证核查再移植"),
checked 2026-12-04 at pinned commits: Orchestra (MIT) and K-Dense (MIT) were ported as above;
PaperSpine (WUBING2023/PaperSpine @ `8b1062c`, MIT) was **not ported** — every skill ships scripts and
duplicates Orange's writing pipeline, and its humanize module is excluded by plan D11c option A
([paperspine.md](paperspine.md)); AutoResearchClaw's `.claude/skills` were **not ported** — unclear
per-skill provenance (several carry K-Dense names) and tied to that project's pipeline
([autoresearchclaw.md](autoresearchclaw.md), [k-dense-scientific-agent-skills.md](k-dense-scientific-agent-skills.md)).

### Planned (from plan D1′, not started)

| Orange item | Source | License per plan | Method per plan | Milestone |
|---|---|---|---|---|
| Sub-agents, permissions, skills, ask-user, spend limits, goal, trajectory judge, model router | Pydantic AI Harness | MIT | used as a library; copy into `third_party/pydantic-ai-harness/<module>/` only when a module must be modified | M0/M1a |
| Sessions, web/terminal shared session, plugin interface | Pax (Pydantic) | MIT | reference rebuild | M1a |
| Experiment ledger tables, provenance envelope, StudyDriver, SubagentBudget | OpenScience | Apache-2.0 (TS) | reference rebuild, keep NOTICE | M1a/M1b |
| Pre-submission checks (the literature connectors: done, written independently, see above) | OpenScience | Apache-2.0 (TS) | reference rebuild | M1a/M1b |
| Compute control plane (local / SSH / Slurm / PBS / Modal) | OpenScience, Hermes | Apache-2.0 / MIT | reference rebuild (RunSpec) | M1b/M3 |
| Skill auto-proposal and curation | EvoScientist AutoSkills, Hermes Curator | Apache-2.0 / MIT | reference rebuild | M2 |
| Task types appearing in model settings | Hermes `register_auxiliary_task` | MIT | reference rebuild | M1a |
| Orange plugin API rules | Hermes plugin contract | MIT | reference rebuild | M2 |
| i18n catalog layout and key-alignment check | Hermes, AgentScope, DeerFlow | MIT / Apache-2.0 | reference rebuild of the layout; Orange writes its own check | M1a |
| Scheduled and event triggers | OpenCode automation | MIT (TS) | reference rebuild | M2 |
| Schema → protocol → server layering, OpenAPI client generation | OpenCode | MIT | reference rebuild | M1a |
| Knowledge-base service structure | AgentScope RAG | Apache-2.0 | reference rebuild (LanceDB underneath) | M1a |
| Evaluation sealing, multi-level reference retrieval, `rubric_status`, reference provenance | Sakana AI-Scientist-v3 | Apache-2.0 | reference rebuild (behaviour) / schema port | M1a/M1b |
| Bounded tree search for experiment debugging | AIDE | MIT | direct port | M2 |
| 4-layer citation verification | AutoResearchClaw | MIT (verified 2026-12-04, see [autoresearchclaw.md](autoresearchclaw.md)) | reference rebuild | M1b |
| Claim–citation match (the DOI 2-of-3 rule: decided, see Done) | OpenDraft | MIT | reference rebuild | M1b |
| Number provenance | data-to-paper | MIT | reference rebuild | M1b |
| Citation support check | PaperQA2 | Apache-2.0 | **not used** — own implementation over Orange's reference library and knowledge-base index (`docs/dev/WRITING.md` part 5; no PaperQA2 dependency, nothing fetched) | M2 |
| Fixed-budget keep-if-better loop | karpathy/autoresearch | no LICENSE file | ideas only | M1a |
| Review form and review panel | Sakana AI-Scientist v1/v2 | RAIL-style | ideas only | M1b / M2 |
| Journal-fit reviewer | academic-research-skills | CC BY-NC 4.0 | ideas only | M1a |
| Hooks, sub-agent interaction, skill experience | Claude Code | proprietary | ideas only | — |

## Tests

`packages/orange-core/tests/porting/` checks every port mechanically: each ported skill parses with
`orange_core.skills` (name equals folder, description length, bilingual, no shadowing, source commit,
attribution, license file, no scripts); each ported JSON schema is a valid JSON Schema and accepts its
upstream examples; each `third_party/<project>/` has `LICENSE`, `UPSTREAM.md` and `CHANGES.md`.
Provenance is also checked generically for everything that ships: every builtin skill that declares
`metadata.orange.source: "<Project>@<commit>"` has a `third_party/<Project>/` record pinned at that
commit and ships the license; a builtin skill without `source` carries no license file and no
"Ported from / Adapted from" text; every `schemas/third_party/<x>/` folder matches a recorded project,
ships its license and names the recorded commit.

```bash
uv run pytest packages/orange-core/tests/porting -q
```
