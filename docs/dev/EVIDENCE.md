# Experiment evidence (E) from imported runs

Orange does not run experiments. The user imports finished runs (`orange run import`) and records, per research point,
which runs belong to the proposed method, the baseline and (optionally) ablation or robustness checks. Deterministic
code (`orange_core.points.evidence`, rule version `experiment-evidence-2`; evidence recorded under
version 1 stays readable and keeps its score) turns the ledger values into E (0-5). No
model is involved. The R checklist is the user's own statement; Orange records who made it and when and cannot check it.
A locked experiment plan answers two of its items instead (see "The experiment plan").

## Selecting runs and values (`points.experiment_evidence`)

A run belongs to a point iff `(run.point_id or experiment.point_id) == point.id`.

**Refused** (nothing is computed; all bad runs are reported at once, `point.evidence_runs_refused`): `not_found`,
`other_point`, `no_point`, `void`, `two_arms` (named in more than one role), `same_files` (same files in two roles),
`unit_mismatch` (method and baseline use different units). A missing split when the metric has several
(`point.evidence_split_ambiguous`) and a metric no named run has (`point.evidence_metric_unknown`) are errors too.

**Excluded** (listed, not counted): `not_succeeded` (also a run of unknown status: no `exit_code` or `status`),
`metric_missing`, `not_finite` (the whole run), `duplicate_files` (within one arm; the lowest id is kept),
`seeds_ambiguous` (below).

For each used run, select observations for the chosen metric and split. An entry uses its own seed, then the
run's only distinct seed if available. Otherwise the seed is unknown.

* A final value (`metrics.json`) replaces the logged value of the same seed. Values of different seeds are all
  kept, each with its own seed; none is ever given another seed.
* A final value without a seed belongs to the only known logged seed. With several known logged seeds it is a
  summary, so the logged values count instead. With none it counts with an unknown seed.
* `run.json` names exactly one seed, the final value carries it, but the log has values of other seeds: nobody can
  tell what the final value stands for. The whole run is excluded (`seeds_ambiguous`); name the seed of each value.
* Values with unknown seeds are dropped when the run has any known seed.

Each observation retains the ledger ID of the value used. The finite-value check still covers every selected entry
before these rules apply.

If some method or baseline observations state a unit and others omit it, Orange adds the `unit_missing` note.
Check that both sides use the same scale. Orange compares the recorded numbers without converting them. When a unit is
missing and the two means look like a fraction and a percentage (one not above 1, the other above 1 and not above 100, 50
to 200 times apart), the note `fraction_and_percent` says so. It is a hint: E does not change.

## The rule

All arithmetic is exact (`fractions.Fraction` of each value's `repr`); squares are compared, nothing is rounded first.

1. Per arm and known seed, the value is the mean of its observations: a repeated seed is one seed.
2. Improvement is method minus baseline for `higher`, the reverse for `lower`.
3. `D` is the oriented mean difference over all units (seed means plus each unknown-seed value). Unknown seeds count
   only here.
4. The comparison is **paired** iff both arms have exactly the same seed set, else **unpaired**.
5. A **stable advantage** needs at least 3 distinct known seeds in both arms, `D > 0`, and
   * paired: `mean(d) > 0`, `mean(d)^2 > var(d)` (n-1) and at most 10 % of the differences `<= 0`;
   * unpaired: mean difference `> 0`, its square `> var_method + var_baseline`, and at most 10 % of all cross pairs
     ties or losses.
   **Stably worse** is the same test with the arms swapped.
6. E, first match wins:

| condition | E | reason |
|---|---|---|
| an arm has no used run | 1 | `no_usable_run` |
| stably worse | 0 | `refuted` |
| stable, at least one used ablation run, significant | 5 | `significant` |
| stable, at least one used ablation run | 4 | `stable_checked` |
| stable | 3 | `stable` |
| `D > 0`, fewer than 3 seeds in an arm | 2 | `too_few_seeds` |
| `D > 0` | 2 | `not_stable` |
| otherwise | 1 | `no_advantage` |

Ablation runs are not judged by value; they only have to be usable runs of the point with the metric.

7. **Significance**: exact two-sided test over doubled midranks (Wilcoxon signed-rank when paired, rank-sum
   permutation otherwise), significant iff `p < 1/20`. Above 200 pairs with a difference, or 100 seeds in both arms
   together when unpaired, the normal approximation with tie and continuity correction replaces it (note
   `p_approximate`); it is significant iff `z^2 > 3.841458820694124`, compared exactly. 5000 seeds per arm take less
   than a second. It first becomes reachable with 6 paired
   seeds, or 4 + 4 (or 3 + 5) unpaired. No test when both arms have zero variance (identical values over seeds usually
   mean the seed had no effect).
8. The seed count given to venue profiles is the smaller arm's number of distinct known seeds.

`passes` means E >= 3 and all five R items true. Only then is the point's evidence type `experiment`. Without passing
evidence it falls back to `reasoning` only if the reasoning verification passed, else to none.
Under `defects-1` a confirmed fatal flaw fails verification and an unresolved one prevents a pass,
while earlier checks required all families to pass and failed only if all rejected (at least two families).
Venue profiles see `experiment` only when at least one method run and one baseline run were used.
The E score cites the used runs, or the named runs when none was usable.

A venue bar one or more points above E is a major gap, so E = 3 is `below` for a tier that wants E >= 4, and weak
evidence can lower a target from `borderline` to `below`.

## The experiment plan (`orange_core.plans`)

A plan is what a person is going to run for one point, written down before. Orange runs nothing of it and generates no
script. Slice `plans` (subject = point id) holds the draft, the locked versions, what the user said about runs and
values, and the user's verdict; `PlanService` is the only writer. The event is the truth, `contract.yaml` a copy
(`plans/files.py`; `docs/dev/COMPUTE.md` §7). User guide: 8.4.

`plans/rules.py` is pure code without a model. `PlanCheck.compare` gives the comparison of the plan page: what is missing
is *progress*, what differs a *deviation*, what only the user can say a *question*. `PlanCheck.evidence` gives
`evidence.plan` at every preview and recording, and answers `preregistered_metric` and `no_post_hoc_metric_swap`.
For each used run it takes every version that may have been in force at its start. First match wins:

| condition | both items | reason |
|---|---|---|
| no used run | cannot tell | `no_run_used` |
| a used run is not matched to the plan, set aside, another item than its arm, or on a dataset not in the plan | cannot tell | `runs_not_in_plan` |
| for a used run none of these versions names the metric | no | `metric_not_in_plan`; `other_version` when a version locked before the import does and only the time in `run.json` excludes it |
| a used run certainly started before version 1 | pre-registered no, swap cannot tell | `locked_after_runs` |
| all versions name the metric, for every used run | yes | `planned_before_runs`; cannot tell with `other_hypothesis` when the card's claim changed since |
| otherwise | cannot tell | `name_open`, `split_open`, `direction_differs`, `start_unknown` |

**Whose answer counts** is `plan.answers[item].source`; `rigor[item]` holds the result.

* *Cannot tell*: the user's answer, as without a plan. A user's *no* counts against a *yes* of the plan.
* `locked_after_runs` and `other_version`: a user's *yes* counts with a note, because it contradicts a time that
  `run.json` states or says where the metric was fixed before.
* `metric_not_in_plan` stays *no*. The way out is the user's word that the value is a planned metric under another name
  (`plan.matched`), which changes the answer itself.

**A run may have the metric under another name.** Where the user said that `acc` is the planned `accuracy`, evidence on
`accuracy` also uses the runs that have only `acc`, and the other way round (`PlanCheck.reading`): a run is read under its
own name first, and `EvidenceRun.metric` / `.split` name the value when its name or its data split is another one (note
`other_split` when a split is). Without such a word, or where two values of a run would fit, the run is not used. The
evidence is what it would be with the files renamed.

**Which dataset a run used** comes from the user, its label, or else the names of explained values that carry a planned
dataset (`cifar100/acc`). A name such as `acc` places no run, also when the user explained it for one dataset: later runs
may hold it too. Where only names of values tell the dataset, each tells it for its own value; the other values of the run
stay open (`dataset_open`). An ablation may leave its dataset out; its value is judged where the values of the others are from.

**Before or after a lock.** An import is compared with a lock by log number: what was imported before a lock started
before it. Everything else rests on the start time in `run.json` and its `start_check` (`docs/dev/COMPUTE.md` §7): a
`zoned` start is exact to 10 minutes, `no_zone` leaves 14 hours before and 12 after, `date_only` another day. A missing or
impossible start is unknown, and so is every start when the dates of locks and imports do not rise as the log does (the
clock was changed). Where the possible versions disagree the answer is *cannot tell*.

`evidence.plan` also lists what a reader should know: how many planned baselines and datasets were compared (a dataset
only when both sides have a value from it; else it is in `one_side`, or the runs are in `dataset_open`), those put
into the plan only after the runs (`added_later`) and those taken out of it after a used run had started
(`dropped_later`), usable runs that were not used or set aside (date and words of the
user), the user's word on the metric, what was still to run, and the other planned metrics with the means of the same
runs. None of this changes E.

**After the recording** the record is a dated snapshot. `PlanCheck.since` compares it with what the user says now about the
runs it uses: set aside, another entry, another dataset, another value as the metric. The plan view has these runs as
`evidence_since`; the pages and the command line name them and ask to record again. `valid`, the status and the files of
the point do not change, and a later version of the plan is no such change.

**Limits.** The times come from a file that the user's own script writes: they can fit, the order is never proven. Who
controls the computer can change the clock, `run.json` and the log. A local time with a false `Z` is not noticed when it
lies before the import, and a wrong clock only when dates are out of order.

## Status rules

Recording is refused while `verifying`, for drafts and archived points. `candidate`, `unverified`, `queued` keep their
status (the next verification uses the evidence); `selected`, `in_progress`, `completed` never change; a point without
current N and F scores never changes. `inconclusive` and `below_bar` become `verified` or `rejected` when the
classification says so. A rejected point can become `verified` with passing evidence. It can become `inconclusive`
only if the new classification is inconclusive and the previous evidence had E = 0.
If reasoning verification failed, inconclusive evidence leaves it `rejected`.
A `verified` point whose reasoning verification passed is never downgraded, but refuting evidence shows in the
conclusion. Any other `verified` point follows the new classification, and becomes `rejected` when reasoning
verification failed. The save rule is applied by verification only.

Recording again replaces the evidence (the event log keeps the old one).

## When evidence stops being valid

* a used run is voided (`void_runs`), or
* a non-empty hypothesis or method gets another text (`card_changed`; white space does not count, and filling an empty
  field completes the claim). The runs tested the old claim.

Invalid evidence keeps its record, but E, R and the evidence type are removed, no verification or venue assessment uses
it, and the point is flagged for a re-check until evidence is recorded again or the point is verified again. The status
does not change. `ExperimentService.mark_run` updates the conclusions of the points that used the run in the same
transaction, whoever calls it; other points are left alone. Every `PointService` weighs the scores by the tier of the
target venue (`venues/weights.py`), so all callers reach the same conclusion. A writing package holds valid evidence as it
was recorded, `plan` included; of invalid evidence it says only that it is invalid and why, and leaves the numbers out.

## Venue verdicts and jobs

Recording or invalidating evidence puts every stored verdict into `outdated_verdicts` until its target is assessed
again. An outdated verdict is still shown (marked), but it is not the highest target reached and supports no
recommendation: without a current verdict that reaches a target the conclusion is `verdict_outdated`.

A change of an own venue profile outdates the verdicts of that target alone (event `point.verdicts_outdated`,
`outdated_reasons[target] = "profile_changed"`; conclusion `verdict_outdated_profile` when that is the only
reason). The point is not flagged `stale`. See `docs/dev/VENUES.md` §1.

A verification takes its evidence in the step that moves the point to `verifying`, where recording is refused. If the
evidence changes before it finishes, the verdicts it made are not stored. If it needed the experiment, or those verdicts
decided its outcome (`verified` or `below_bar`), it ends `inconclusive` (`evidence_run_void` or
`evidence_card_changed`). A failed reasoning verification keeps its own rejection. An
assessment that started with other evidence stores nothing (`skipped:evidence_changed`). Both compare and write in one
transaction. A re-score never carries E over; the reducer derives it from the evidence.
