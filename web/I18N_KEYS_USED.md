# Domain message keys used by the web UI

The web UI keeps its own strings in `content/locales/{en,zh-CN}/web.json` and
`web.<part>.json` files (the loader rule is in `web/app/src/i18n/catalogs.ts`: all files of a locale
are merged into one flat namespace, and a key must start with its file's prefix). Domain labels come
from the namespaces owned by other areas, listed below. Lookups go through `useT().label(key | [key, fallbackKey])`
(`web/app/src/i18n/useT.ts`): the first key present in the catalog wins; if none exists the UI shows the
humanized last key segment (`points.status.below_bar` → “Below bar”), so a missing key never breaks a page.

Status column: ✓ = present in `content/locales/en` when this file was written, ✗ = missing (fallback in use).
Run `pnpm --dir web test` — `i18n.test.tsx` also checks that every static `web.*` key used in the source exists in both locales.

## Research points (`points.*`, owner: points)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `points.status.<status>` | candidate, unverified, queued, verifying, verified, inconclusive, below_bar, rejected, selected, in_progress, completed, archived | ✓ | Status badges, kanban column titles, filters, history, overview counts |
| `points.stage.<stage>` | planning, experimenting, analyzing, writing, reviewing | ✓ | Stage badge on point detail |
| `points.flag.<flag>` | needs_input, paused, failed, stale | ✓ | Flag badges (needs_input links to the inbox) |
| `points.origin.<origin>` | agent, user | ✓ | Origin badge, origin filter |
| `points.conclusion.<value>` | recommend, doable_with_gaps, not_recommended | ✓ | Conclusion line / badge |
| `points.dimension.<X>` | N, S, F, V, C, E | ✓ | Score bar names (N S F V C E) |
| `points.view.heading.rigor` | rigor | ✓ | Name of the 7th dimension (R, rigor checklist) |
| `points.rigor.<item>` | preregistered_metric, fair_baseline, no_leakage, sealed_evaluator, no_post_hoc_metric_swap | ✓ | Rigor checklist items |
| `points.status_label.verified_<evidence_type>` | verified_reasoning, verified_experiment, verified_reasoning_checked, verified_revision_unchecked | ✓ | Evidence badge; checked points show the open-fix count, revised and unchecked ones say so |
| `points.review.*` | heading, outcome.<outcome>, limit, group.<state>, proof, source, repair, no_repair, raised_by, second_opinion, verdict.<verdict>, note.<code>, disputed, disputed_repairable, kind.<kind>, arguments, counterexamples, effect.<effect>, earlier_rule, earlier_rule_verify, outdated, outdated_verify, waiting | ✓ | Reasoning-check result, fatal / unsettled claims, to-do list and old-rule note |
| `points.fix_error.<reason>` | no_check, no_such_item, not_a_fix, busy | ✓ | Refused reasoning to-do tick |
| `points.evidence.reason.<code>`, `points.evidence.note.<code>`, `points.evidence.run_reason.<code>`, `points.evidence.arm.<arm>`, `points.evidence.better.<dir>` | codes of `ExperimentEvidence` | ✓ | Experiment evidence section and dialog on the point page |
| `points.evidence.{title,none,statement,recorded_by,rigor_open,void,lowers_verdict}`, `venues.gap.evidence_hint` | fixed keys | ✓ | Experiment evidence section; hint in the venue matrix |
| `points.validation_kind.<kind>` | experiment, reasoning, undecided | ✓ | Validation plan badge |
| `points.action.<core action>` | create, enqueue, age_out, request_verify, dequeue, start_verify, finish_verify, abort, retry, select, start_work, advance_stage, complete, archive, restore, purge | ✓ | History entries without a status change (`Transition.action`); open set, humanized when missing |
| `points.reason.<code>` (full key in `conclusion.reason_key`) | novelty_refuted_by, novelty_low, feasibility_low, below_bar, legacy_scores, judges_disagree, low_composite, meets_target, borderline_target, … | ✓ | Conclusion line reason, formatted with `conclusion.args` (`target` ids shown as venue names) |
| `points.next_step.<code>` (full key in `conclusion.next_step_key`) | archive, rethink, retarget, rescore, score, verify, close_gap, select, start_work, … | ✓ | Conclusion line next step |
| `points.transition_error.<reason>` | not_allowed, needs_input, paused, direction_not_confirmed, primary_venue_missing, … | ✓ | 409 `point.invalid_transition` messages (`details.reason`); `needs_input` / `paused` also explain hidden Verify/Select on the detail page |
| `points.view.label.<x>` | datasets, compute, est_cost, rationale | ✓ | Resources block, venue-fit rationale |
| `points.rating.*` | question, answer.<answer>, heading.{mve_plan,resources}, no_works, your_answer, orange_view, score, score_no_target, checked, early, defect.<state>, closest_work, not_verified_alone, not_retired, blind, not_blind.<code>, first_blind_stays, changed, in_project, set_done, nothing, table.* | ✓ | Blind rating page, the section and dialog "My rating" |

## Venues (`venues.*`, owner: venues)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `venues.level.<level>` | meets, borderline, below, out_of_scope | ✓ | Venue-fit matrix verdicts, highest target in the list view |
| `venues.confidence.<confidence>` | low, medium, high | ✓ | Venue-fit matrix confidence |
| `venues.disclaimer.tier, venues.no_probability` | tier, no_probability | ✓ | Footnote under the venue-fit matrix |
| `venues.priority.<priority>` | primary, secondary, fallback | ✓ | Priority column of the venue-fit matrix; Select dialog target list; Settings → Target venues |
| `venues.kind.<kind>` | tier, venue | ✓ | Settings → Target venues (profile kind badge) |
| `venues.save.threshold.<threshold>` | borderline, meets | ✓ | Settings → Target venues (when to keep a point) |
| `venues.stale`, `venues.stale.fields` | — | ✓ | “Data may be outdated” badge (Settings → Target venues) and line (venue-fit matrix), §5.21 |
| `venues.confidence.low_estimate` | — | ✓ | Low-confidence estimate (non-CS / Chinese-language targets, §5.4 item 5): badge title in Settings, ≈ marker and legend in the venue-fit matrix |
| `venues.verified.no` | — | ✓ | Title of the “Modified file” badge (built-in profile whose SHA-256 does not match) |
| `venues.data.unconfirmed` | — | ✓ | Settings → Ranking lists (CCF entries the official list does not confirm) |
| `venues.import.<code>` | jcr_year_warning, ccf_official_unavailable, ccf_official_kept, ccf_from_file, ccf_pdf_changed, ccf_tier_conflicts, ccf_unconfirmed, … | ✓ | Settings → Ranking lists (warnings of an import or download, rendered from `code` + `params`; the refusal notes stand outside the collapsed list) |
| `venues.feasibility.<code>` | language_unsupported, ai_disclosure_required, ai_policy_stale, … | ✓ | Format / policy notes of a verdict (falls back to the note's own message) |
| `venues.record.*` | title, scope, scope_verdict.<v>, similarity, similarity_basis, similarity_exemplars, skipped, judges, judge, judge_failed, strengths, weaknesses, missing, caps, composite, ranks, basis, prompts, notes | ✓ | Judgment record in the venue-fit matrix (§5.4 item 3) |
| `venues.cap.<cap>` | threshold_major, threshold_minor, feasibility_blocking, partial_scope | ✓ | Judgment record: why a level was capped |
| `venues.system.<system>` | ccf, jcr, cas2025, sjr, scopus, cssci, doaj, … | ✓ | Judgment record: ranks seen and the evaluation basis (Settings uses the server's localized `label`) |
| `venues.rank.imported` | — | ✓ | Judgment record: ranks from a list the user imported |

## Questions (`questions.*`, owner: questions)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `questions.category.<category>` | budget, dataset, default_param, ethics, hypothesis, metric, ordering, other, scope, venue, wording | ✓ | Inbox question meta line (open set; humanized when missing) |

## Models (`models.*`, owner: models)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `models.role.<role>.name` | orchestrator, direction_clarifier, explorer, literature_scout, novelty_critic, judge, venue_assessor, experiment_designer, experiment_engineer, data_analyst, writer, typesetter, citation_verifier, reviewer, outliner, section_writer, latex_fixer, methods_reviewer, citation_reviewer, embedder, reranker, run_monitor | ✓ | Routing table, explore panel agents, budget by role, history actors (`common.actor.agent`). Explorer sub-roles use `web.role.explorer.{gap,transfer,data}`; other sub-roles render as “<role name> · <Sub>” |
| `models.source.<source>` | task, project, app, unset | ✓ | Routing source badge |
| `models.kind.<kind>` | openai-compatible, anthropic-compatible, gemini, local | ✓ | Provider protocol column / add-provider select |
| `models.region.<region>` | cn, intl, local | ✓ | Provider region |
| `models.status.<status>` | key_present, key_missing, disabled | ✓ | Provider / API key badges |
| `models.training_use.<value>` | unknown, not_stated, no, yes, opt_out, unpaid_only | ✓ | Built-in provider data-policy notes |
| `models.pin.<code>` | any project-level `pin_note` code | ✓ | Routing table pinning notes (routing warnings) |
| `models.warning.<code>` | dropped (with args `model`, `role`, `source`, `scope`), panel_role_model_ignored | ✓ | Settings → Routing: fallback warnings and panel warnings |

## Compute and runs (`compute.*`, owner: compute / experiments)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `compute.kind.<kind>` | local, ssh | ✓ | Settings → Compute servers (kind column; `local` = "This computer") |
| `compute.warning.<key>` | probe_incomplete, python3_missing, no_remote_workdir | ✓ | Connection-test warnings |
| `compute.run_status.<status>` | succeeded, failed, cancelled, unknown | ✓ | Point detail → Runs, the Experiments page (status column / filter) and the run page |
| `compute.mark.<mark>` | for_paper, void, none | ✓ | Run mark badges (point detail, Experiments page, run page, values source view) |
| `compute.provenance.<value>`, `compute.provenance.field.<field>` | complete, partial; the 10 provenance fields, and `contract_sha256` when recorded | ✓ | Provenance badge and its tooltip (missing fields); the run page's Provenance box and the values source view label each field |
| `models.locality.<locality>` | this_machine, own_server (`{host}`), network_unflagged | ✓ | Settings → providers, "where prompts go" column |
| `errors.compute.*` | ssh_host_key_unknown, ssh_auth_failed, … (formatted with the check's `details`) | ✓ | Failed connection tests |

## Writing packages and the cost baseline (`papers.*`, `budget.*`, `literature.*`)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `papers.warning.<code>` | point_not_verified, point_stale, point_needs_input, no_venue, venue_data_outdated, no_references, run_provenance_partial | ✓ | Warnings after “Export writing package” on point detail and in the board's List view (args `point_id`, `detail`; a status in `detail` is shown as `points.status.<status>`) |
| `budget.report.note.<code>` | no_data, unknown_prices, estimated_prices, no_literature_counts | ✓ | Notes under the cost baseline (Settings → Budget) |
| `literature.source.<service>` | openalex, crossref, arxiv, dblp, openreview, europepmc, semantic_scholar, doi, datacite, opencitations, unpaywall | ✓ | Literature requests per source in the cost baseline; source names in Settings → Literature sources (when `GET /apis` has no label) |
| `literature.api_status.<state>` | ok, idle, backing_off (`{seconds}`), rate_limited, exhausted, auth_failed, blocked, unavailable, off | ✓ | Status badge of each literature service (Settings → APIs; also `orange api list`) |
| `literature.api_status.hint.<state>` | backing_off (`{until}`), rate_limited, exhausted, auth_failed, blocked, unavailable | ✓ | Explanation under a status badge that is not ok / idle / off |
| `literature.api_status.{requests_today,pacing,window}` | `{count}` (plural) / `{seconds}` / `{remaining}`, `{limit}` | ✓ | Today's requests, Orange's pacing and the window the service reported |
| `literature.api_status.<kind>_terms` | semantic_scholar (fallback `web.settings.apis.terms_fallback`) | ✓ | Terms note of an API with `terms` (non-commercial Semantic Scholar) |
| `literature.privacy.mode.<mode>` | off, keywords_only, full | ✓ | Hint under "What may be sent" (Settings → Literature sources) |

## Paper projects (`papers.*`, owner: papers; `docs/dev/WRITING.md` part 4)

The web keeps its own short labels (`web.paper.status.<status>`, `web.paper.type.<type>`, `web.paper.action.<action>`,
`web.paper.build.stage.<stage>`, `web.paper.history.<event>`, `web.paper.gates.<row>`, `web.paper.ai.*`); domain messages
come from the shared catalog:

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `papers.language.<lang>` | en, zh-CN | ✓ | Paper language badge, "Start a paper" language select |
| `papers.status.<status>` | draft … archived | ✓ | Fallback of `web.paper.status.<status>` (timeline) |
| `papers.action.<action>` | confirm_outline, mark_submittable, reopen, cancel, resume, archive, restore | ✓ | Fallback of `web.paper.action.<action>` |
| `papers.section.<name>` | abstract, introduction, related-work, method, experiments, conclusion, scope, background, taxonomy, discussion, preliminaries, main-results, proofs, position, alternative-views, call-to-action, acknowledgements | ✓ | Section names (sections box, review items, proposals, timeline); other names shown as they are |
| `papers.engine.<engine>` | texlive, docker, tectonic | ✓ | Build box engine line |
| `papers.source.<code>` (stage sanitize), `papers.cite.<code>` (stage citations), `papers.figure.<code>` (stage figures), `papers.build.<code>` (other stages) | build issue codes, args `token, detail, key, message, figure` | ✓ | Build errors and warnings (`last_build.issues`), as the CLI renders them |
| `papers.lint.<code>`, `papers.lint.suggest_*` | unsourced_number (args `number, context`), unknown_value_key, invalid_value_key (`key`) | ✓ | "Check numbers" findings |
| `papers.cite.<code>` | unknown_citekey, unverified_citekey, retracted_citekey, retraction_unknown, expression_of_concern, raw_cite_command, malformed_citation, todo (args `key, token`) | ✓ | "Check citations" findings |
| `papers.gate.<gate>` | authors, lint_numbers, citations, todos, sources, disclosure_not_placed, disclosure_missing, build, build_outdated, undefined_citations, undefined_references, review_missing, review_blockers, review_outdated (arg `count`) | ✓ | "Ready to submit?" checklist (failing gates) |
| `papers.review.kind.<kind>` | pre_submission_self_check, external_review_aid | ✓ | The label of the self-check box and of every round (a self-check, never the venue's review); the external-review result (`external_review_aid`) |
| `papers.review.md.section_status.<status>`, `papers.review.md.notes`, `papers.review.md.unassigned` | revised, unchanged, failed, rejected, too_long; — ; arg `items` | ✓ | What the revision did to each section of a round, the reviser's notes, the items left to the authors |
| `papers.status_reason.<code>` | sources_changed, aborted | ✓ | Timeline: reasons of status changes made by Orange (a user's reason is shown as written) |
| `papers.review.md.severity.<s>`, `papers.review.md.origin.<o>`, `papers.review.md.action.<a>`, `papers.review.md.verdict.<v>`, `papers.review.md.downgraded.<reason>` | blocker/major/minor; methods/citations/check; changed/declined/not_addressed; pass/fail/unclear/not_applicable; quote_not_found/quote_only (arg `proposed`) | ✓ | Review items, the revision's answers, the rigor checklist |
| `papers.review.check.<code>` and `.fix` | Orange's own findings (hidden_text, todo_left, unverified_citekey, …; args from the item) | ✓ | Items of origin `check` |
| `points.rigor.<item>` | the rigor checklist items | ✓ | Rigor verdicts of a round |

## Data & figures (`data.*`, `papers.figure.*`, `repro.*`; docs/dev/COMPUTE.md §11–12, WRITING.md §7)

The page's own strings are `web.results.*` (`content/locales/{en,zh-CN}/web.results.json`, incl. `web.nav.results`).

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `data.kind.<kind>` | raw, processed | ✓ | Dataset kind column |
| `data.status.<status>` | ok, changed, unchecked, missing | ✓ | Whether a dataset's files changed since its fingerprint |
| `data.manifest_status.<status>` | match, differs, not_recorded, no_manifest | ✓ | The run page's data-manifest line and the values source view (the run's recorded hash against the current manifest) |
| `data.warning.<code>` | symlink_skipped, dir_skipped, hidden_skipped, special_file_skipped, unsafe_name_skipped, manifest_not_written (arg `path` from `code:path`) | ✓ | Warnings after an import or registration |
| `papers.figure.<code>` → `web.results.figure.problem.<code>` | figure_provenance_missing, figure_provenance_invalid, figure_provenance_mismatch, figure_generated; figure_unreadable (web) | ✓ | Why a figure's provenance is not valid (args `figure`, `detail`), worded as the build does |
| `web.results.warning.<code>` | no_numeric_label, label_ascii_fallback, runs_capped, missing, duplicate_entries (arg `detail`) | ✓ | Chart / table selection warnings (`code:detail`) |
| `web.results.repro.reason.<reason>` → `repro.readme.snapshot_<reason>` | missing, link, outside_workspace, too_large, unreadable, not_a_file, not_shared, hidden_file, too_many, not_found, void; code-snapshot reasons | ✓ | What a reproduction package left out |
| `web.results.repro.warning.<code>` | provenance_partial, data_manifest_differs, files_changed, env_lock_differs, env_lock_missing, code_missing_commit, code_no_repo, code_too_large, code_failed, file_excluded (args `run`, `detail`) | ✓ | Reproduction-package warnings |
| `compute.mark.<mark>` | for_paper, void | ✓ | Marks of the runs a figure or table names, and of the runs to choose |
| `errors.data.*`, `errors.results.*`, `errors.repro.*` | path_invalid (`details.reason`), already_registered, ambiguous_values, figure_exists, … | ✓ | Refusals |

## Experiments page (`web.runs.*`, `web.nav.runs`; `web.runs.json`)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `web.nav.runs` | — | ✓ | Navigation item "Experiments" |
| `web.runs.*` | columns, filters, marks, import, charts, … | ✓ | The Experiments page, run page and import dialog |

## Experiment plan (`plans.*`, owner: plans; `web.plan.*`; `web.plans.json`)

`plans.*` is shared with the command line and the files that Orange writes: the page composes its sentences with the
same parameters (`web/app/src/lib/plan.ts` beside `orange_cli/commands/exp.py`).

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `plans.field.<field>` | hypothesis, card_hypothesis, method, metrics, …, name, better, note, reason | ✓ | Labels of the form, missing and refused entries, what a version changed |
| `plans.problem.<code>` | too_long, too_many, … (codes of `plan.invalid`) | ✓ | What is wrong with an entry |
| `plans.question.<kind>`, `plans.deviation.<kind>` | run_not_said, dataset_not_said, name_open, split_open; other_dataset, started_before_lock, changed_after_start, metric_absent, not_measured | ✓ | Results beside the plan |
| `plans.compare.*`, `plans.time.*`, `plans.why.*`, `plans.count`, `plans.count_fixed`, `plans.target.*`, `plans.lock.*`, `plans.note.*`, `plans.file.*`, `plans.verdict.*`, `plans.sheet.*` | — | ✓ | Plan page |
| `plans.answer.<reason>`, `plans.evidence.*` | planned_before_runs, metric_not_in_plan, locked_after_runs, … (`_user`: the user's answer counts) | ✓ | Evidence dialog and section |
| `web.plan.*` | status, card, form, conflict, lock, runs, values, versions, … | ✓ | Plan page and the line on the point page |

## Paper page (`web.paper.*`; `web.paper.json`)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `web.paper.*` | values, external, preview, review, … | ✓ | Paper page panels: values, external review dialog, PDF preview, review accept |

## Skills (`web.skills.*`; `web.skills.json`)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `web.skills.*` | override, diff, keep, scripts, confirm, title, … | ✓ | Settings → Skills: override lifecycle and consent |

## Chat history (`web.chat_history.*`; `web.chat_history.json`)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `web.chat_history.*` | rename, delete, title, subtitle, … | ✓ | The conversation list beside the chat |

## Jobs and direction (owner: explore)

`job.progress` carries stable keys (contract b): `progress.phase` and `progress.agents[].activity_key` (+ `args`).
The free-text `activity` is only a fallback (no key, no message for the key, or args missing).

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `explore.phase.<phase>` → `jobs.phase.*` → `web.jobs.phase.<phase>` | starting, clarifying, scanning, waiting, context, exploring, deduplicating, screening, scoring, selecting, verifying, assessing, round_completed, reporting, blocked, paused, done | ✓ | Explore panel phase, overview running jobs (open set; humanized when missing) |
| `explore.activity.<activity_key>` (ICU, formatted with `args`) | starting, clarifying, scanning, waiting, exploring, screening, scoring, verifying_queue, reasoning, assessing, reporting | ✓ | "What each agent is doing"; falls back to the server's `activity` text |
| `explore.checklist.<item>` → `web.direction.item.<item>` | domain, problem, method, data, metric, compute | ✓ | Direction clarification checklist |
| `explore.level.<value>` | low, medium, high | ✓ | Sub-direction heat / competition / compute (free text shown as is) |
| `jobs.kind.<kind>` → `web.jobs.kind.<kind>` | explore, verify, scan, analyze, write, review | ✗ (web fallback) | Job list, overview running jobs |
| `jobs.state.<state>` → `web.jobs.state.<state>` | pending, running, waiting_input, paused, completed, failed, cancelled, orphaned | ✗ (web fallback) | Job state badge |
| `errors.jobs.orphaned` → `web.explore.orphaned_hint` | — | ✓ | Explanation on orphaned jobs (which offer Resume and Cancel) |
| `errors.<job.reason>` | e.g. jobs.step_failed | ✓ | Why a job failed (else the job's `error` text) |

## Shared (`common.*`, `workspace.*`, `errors.*`, owner: foundation)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `common.app_name / cancel / save` | app_name, cancel, save | ✓ | Header, dialogs, forms |
| `common.locale.<locale>` | en, zh-CN | ✓ | Locale switcher options |
| `common.actor.<kind>` | user, agent, system | ✓ | History timeline actor (`{name}` = role label of `actor.id`) |
| `workspace.locale.ui / agent / paper` | ui, agent, paper | ✓ | Settings → Language field labels |
| `errors.<code>` | any code, e.g. models.role_unknown, models.provider_exists, question.not_open, point.invalid_transition | ✓ | Any `ApiError.code`, formatted with the envelope's `details` as ICU values; then `web.error.code.<code>` (codes not in a domain catalog, e.g. `job.already_running`); then the server `message`. A 409 is shown as "changed elsewhere — refresh" only for code `conflict` |

Enum values are the stable English keys from `web/sdk/src/types.ts`; when a new value appears (e.g. a new question
category or job phase) only the catalog needs a new key — no web change.
