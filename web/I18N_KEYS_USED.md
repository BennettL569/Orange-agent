# Domain message keys used by the web UI

The web UI keeps its own strings in `content/locales/{en,zh-CN}/web.json` (`web.*`). Domain labels come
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
| `points.status_label.verified_<evidence_type>` | verified_reasoning, verified_experiment | ✓ | “Verified (reasoning)” / “Verified (experiment)” badge |
| `points.validation_kind.<kind>` | experiment, reasoning, undecided | ✓ | Validation plan badge |
| `points.action.<core action>` | create, enqueue, age_out, request_verify, dequeue, start_verify, finish_verify, abort, retry, select, start_work, advance_stage, complete, archive, restore, purge | ✓ | History entries without a status change (`Transition.action`); open set, humanized when missing |
| `points.reason.<code>` (full key in `conclusion.reason_key`) | novelty_refuted_by, novelty_low, feasibility_low, below_bar, legacy_scores, judges_disagree, low_composite, meets_target, borderline_target, … | ✓ | Conclusion line reason, formatted with `conclusion.args` (`target` ids shown as venue names) |
| `points.next_step.<code>` (full key in `conclusion.next_step_key`) | archive, rethink, retarget, rescore, score, verify, close_gap, select, start_work, … | ✓ | Conclusion line next step |
| `points.transition_error.<reason>` | not_allowed, needs_input, paused, direction_not_confirmed, primary_venue_missing, … | ✓ | 409 `point.invalid_transition` messages (`details.reason`); `needs_input` / `paused` also explain hidden Verify/Select on the detail page |
| `points.view.label.<x>` | datasets, compute, est_cost, rationale | ✓ | Resources block, venue-fit rationale |

## Venues (`venues.*`, owner: venues)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `venues.level.<level>` | meets, borderline, below, out_of_scope | ✓ | Venue-fit matrix verdicts, highest target in the list view |
| `venues.confidence.<confidence>` | low, medium, high | ✓ | Venue-fit matrix confidence |
| `venues.disclaimer.tier, venues.no_probability` | tier, no_probability | ✓ | Footnote under the venue-fit matrix |
| `venues.priority.<priority>` | primary, secondary, fallback | ✓ | Priority column of the venue-fit matrix; Select dialog target list |

## Questions (`questions.*`, owner: questions)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `questions.category.<category>` | budget, dataset, default_param, ethics, hypothesis, metric, ordering, other, scope, venue, wording | ✓ | Inbox question meta line (open set; humanized when missing) |

## Models (`models.*`, owner: models)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `models.role.<role>.name` | orchestrator, direction_clarifier, explorer, literature_scout, novelty_critic, judge, venue_assessor, experiment_designer, experiment_engineer, data_analyst, writer, typesetter, citation_verifier, reviewer, embedder, reranker, run_monitor | ✓ | Routing table, explore panel agents, budget by role, history actors (`common.actor.agent`). Explorer sub-roles use `web.role.explorer.{gap,transfer,data}`; other sub-roles render as “<role name> · <Sub>” |
| `models.source.<source>` | task, project, app, unset | ✓ | Routing source badge |
| `models.kind.<kind>` | openai-compatible, anthropic-compatible, gemini, local | ✓ | Provider protocol column / add-provider select |
| `models.region.<region>` | cn, intl, local | ✓ | Provider region |
| `models.status.<status>` | key_present, key_missing, disabled | ✓ | Provider / API key badges |

## Jobs and direction (owner: explore) — not written yet; the UI falls back to `web.*` copies

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `jobs.kind.<kind> → web.jobs.kind.<kind>` | explore, verify, scan | ✗ | Job list, overview running jobs |
| `jobs.state.<state> → web.jobs.state.<state>` | pending, running, waiting_input, paused, completed, failed, cancelled, orphaned | ✗ | Job state badge |
| `jobs.phase.<phase> → web.jobs.phase.<phase>` | exploring, deduplicating, screening, scoring, verifying, assessing, reporting, scanning, done | ✗ | Explore panel phase (open set; humanized when missing) |
| `direction.checklist.<item> → web.direction.item.<item>` | domain, problem, method, data, metric, compute | ✗ | Direction clarification checklist |

## Shared (`common.*`, `workspace.*`, `errors.*`, owner: foundation)

| Key pattern | Values | Present | Used for |
|---|---|---|---|
| `common.app_name / cancel / save` | app_name, cancel, save | ✓ | Header, dialogs, forms |
| `common.locale.<locale>` | en, zh-CN | ✓ | Locale switcher options |
| `common.actor.<kind>` | user, agent, system | ✓ | History timeline actor (`{name}` = role label of `actor.id`) |
| `workspace.locale.ui / agent` | ui, agent | ✓ | Settings → Language field labels |
| `errors.<code>` | any code, e.g. models.role_unknown, models.provider_exists, question.not_open, point.invalid_transition | ✓ | Any `ApiError.code`, formatted with the envelope's `details` as ICU values; then `web.error.code.<code>` (codes not in a domain catalog, e.g. `job.already_running`); then the server `message`. A 409 is shown as "changed elsewhere — refresh" only for code `conflict` |

Enum values are the stable English keys from `web/sdk/src/types.ts`; when a new value appears (e.g. a new question
category or job phase) only the catalog needs a new key — no web change.
