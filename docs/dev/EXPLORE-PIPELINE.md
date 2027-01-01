# Explore / verify / scan pipelines — design (build v0.1)

Plan references: §5.5 (long-running exploration), §5.2–§5.4 (state machine, scoring, venue fit),
§5.6 (questions), D5 (durability), D1′ (DeepScientist funnel, OpenCode /goal verdicts, OpenScience
StudyDriver ideas). Code lives in `orange_core/explore/` (pipelines) and is driven through
`orange_core.jobs.JobContext` (ARCHITECTURE §6). **Flow is deterministic code; only judgments
are LLM calls** (plan §3 principle 2).

## 1. Direction intake

* `direction/direction.md` is user-authored and authoritative (file authority rule §5.1).
  `DirectionService.set_text()` writes it and commits `direction.set {text_sha256}`. A changed text
  flags all non-archived points `stale` (reason `direction_changed`).
* **Analyze** (LLM, role `direction_clarifier`, prompt `direction_clarifier/analyze`): returns the
  6-item checklist `domain, problem, method, data, metric, compute`, each
  `{present: bool, value: str|None, evidence: str|None}`. `missing >= 3` ⇒ **coarse**, else
  **detailed** (computed in code from the checklist, not by the model). Commit `direction.analyzed`.
  It runs as its own durable **`analyze` job** (`analyze_direction_pipeline`). `PUT /direction`
  starts it whenever the text changed and returns the view at once; the checklist arrives over SSE
  (`direction.analyzed`). An analysis of an outdated text is recorded as `superseded`. The explore
  job's direction gate repeats the analysis if the current text has none. The API and the web
  call a coarse direction **`rough`** (`kind: rough | detailed | null`); the engine and the events
  keep `coarse`.
* **Detailed**: for every missing item ask one blocking question (category map: domain→scope,
  problem→hypothesis, method→other, data→dataset, metric→metric, compute→budget). Answers and
  sourced assumptions are rendered into `direction/clarifications.md`.
* **Coarse** ⇒ **scan job**: deterministic literature retrieval (OpenAlex: last 3 years, top cited +
  newest, via `LiteratureService`), then LLM synthesis (`direction_clarifier/scan_synthesis`) of
  3–8 sub-directions `{title, summary, heat, competition, compute_need, venue_match, key_works[]}`
  where `key_works` must be keys of retrieved works (others are dropped and logged). Write
  `direction/scan.md`, commit `direction.scanned`, then ask a blocking `scope` question whose
  options are the sub-direction titles (no numbering prefixes; clients number them; the answer may
  list several: "1,3"). The explore job does not start layer 1 until sub-directions are selected
  (`direction.subdirections_selected`), either by answering the question or directly through
  `POST /direction/subdirections` (`orange direction select 1,3`). An answer that names no
  sub-direction is kept as a note and the question is asked again. The answer route applies a
  direction answer at once (`DirectionService.apply_answer`): the scope answer selects the
  sub-directions (or the follow-up question is asked right away, so the inbox is never empty while
  nothing can proceed), and a clarification answer is written to `clarifications.md`; the explore
  gates apply the same answer again idempotently. The scan runs as a **`scan` job**
  (`POST /direction/scan`, `orange direction scan`); inside an exploration, the scope gate runs the
  same scan when the current text was not scanned yet.

## 2. Explore job (rounds)

Params: `hours, budget (display currency), max_rounds (<=50), depth quick|standard|deep, top_k,
explorers, keep_awake, use_my_reasons`. Defaults from `[explore]`/`[budget]` in `orange.toml`, except
`use_my_reasons`: only a client that showed the user the text (`GET …/judgement`) sends `true`; anything else
passes nothing on.

Each round `r`:

0. **Literature watch** (first round of a run only; `_literature_watch`): up to
   `[explore] literature_watch_points` (default 3; 0 = off) verified / selected / in-progress points
   whose last check (`point.literature_checked`, else the verification) is older than
   `literature_watch_days` (default 30). Step `watch:pick` chooses them; per point, the literature
   search, the works not already known (`new_works`: key not among its closest works, published in or
   after the year of the last check; undated works are left out), and only when there are some one
   `novelty_critic/screen` call. A collision records `point.literature_checked {new_keys,
   collided: true, work}` (work = the key), flags the point `stale` (`new_literature`) and adds a
   `literature_collision` finding naming the paper; otherwise the check date moves on. The point's
   own budget running out or a literature / model failure skips that point without recording a check
   (it stays due); a lookup counts as failed when no work came back and no search was answered
   (`lookup_failed`: every source of every query failed — offline, rate-limited, blocked), while one
   answered search, even an empty one, is a valid check. A job or project budget pauses the job.
1. `ctx.checkpoint()`; stop checks (code): time window (`ctx.now()` vs start + hours), budget
   (`BudgetService.check`), `max_rounds`, `idle_rounds >= idle_rounds_stop`. Round verdict follows
   the /goal contract: `done | continue | blocked | paused | wait` (blocked = waiting on a
   direction-level question; paused = budget exhausted or user pause).
2. **Context** (step): direction + clarifications + selected sub-directions, existing point titles &
   hypotheses, negative memory (archived negative points with reasons), findings memory (lessons
   from previous rounds, max ~20 bullet lines). A negative-memory entry says whether the user does not want it
   (`by_user`: the last archive action was the user's, "never suggest again" on a point Orange had archived
   included, or the user rated it "not worth it"; `at_seq`: of the last archive action). The prompt lists the newest 100 of those first, then the last 40 others, so newer failures of
   Orange's never push out an idea the user does not want; failed points the user archives count among the 100.
   The reason of an entry is a code; what the user typed is not recorded here (`_negative_lines` puts a fixed
   text in its place). It reaches the explorers only as a **researcher note** (`orange_core.explore.judgement`):
   with the job's `use_my_reasons` and, checked anew every round, `[explore] use_my_reasons`, the same step
   records `notes: {text, ids}`, the block `<researcher_notes>` of the three explorer prompts (version 2). Per
   point the newest sentence of the user's: the reason of the present rating or the one for archiving, and the
   work named in the rating; an answer without either says nothing. A line quotes the title and hypothesis that
   were rated, not the present ones. One
   line per reason, newest first, at most 15 lines, 365 days and 300 characters of a reason; every part is
   cleaned (`_part`: invisible characters, line breaks, quotes, and every `<` that could start a tag; formulas
   like `α < β` stay). Titles, hypotheses and reasons in `<known_points>` and `<negative_memory>` and the lines of
   `<findings_from_earlier_rounds>` get the same cleaning except for the quotes (`plain_line`), and no cut. Only what the user of this project typed counts (`points.ratings.is_mine`;
   imported projects: see the end of this section), and not what is held back (`point.note_withheld`). Before the calls the run records a finding `my_reasons` with the
   point ids, once and again when they change; the report always shows it and the prompt block `findings` never
   does. No other role gets the notes: a judge that read them would score by them. (The chat's point tool has the
   archive reason in the history of a point, whatever is held back: `docs/dev/PRIVACY.md`.) A context recorded without
   `notes` (older runs) reads as "none".
3. **Layer 1 — explorers** (parallel steps, `asyncio.gather` over `ctx.step`): perspectives
   `gap` (literature gaps), `transfer` (method transfer), `data` (new data / benchmark). Each runs
   with a clean context and returns `<= cards_per_explorer` `ExplorerCard`s (≤ ~2k tokens):
   `title, problem, hypothesis (falsifiable), motivation, method, datasets, claimed_delta,
   validation_idea, search_queries (2–4), risks`.
4. **Dedupe** (pure code): against existing points, negative memory and the round itself
   (rapidfuzz `token_set_ratio` on title + hypothesis ≥ 85 ⇒ drop with `duplicate_of`). Against an entry
   with `by_user` a card is also dropped when `same_words` ≥ 45: the Dice coefficient of the two texts'
   words, for Chinese text of its pairs of neighbouring characters (`token_set_ratio` splits at spaces, so a
   Chinese sentence is one word to it and a small rewording passes). On the hand-written ideas of
   `tests/explore/reworded_ideas.py` light rewordings lie at 52-73, other ideas of the same direction at most
   at 31, and the same idea in completely different words at 8-36: that one is not recognised. Near neighbours
   of a blocked idea are at risk: of 10 further hand-written ones (same data set, same measure, another mechanism)
   5 were dropped although they are other ideas (`same_words` 35-78, median 48); both user guides warn about it.
   Real cards have not been measured. The stricter rule is for `by_user` alone, because everywhere else a card dropped
   by mistake is an idea lost.
5. **Cheap novelty screen** per card: step = literature lookup with the card's queries
   (`pipelines.novelty_lookup`: an any-term query of the strongest of those keywords, the queries,
   OpenAlex citation-graph neighbours of the first hits by id, local BM25 ordering against the whole
   card — a record without abstract keeps its retrieval place only when its title covers a query;
   keywords-only privacy mode respected, see `docs/dev/NOVELTY-RETRIEVAL.md`) → ≤ 10 unique
   works; step = `novelty_critic/screen`
   (prefer a model family different from the explorer's) returns
   `{n_score, refuted_by: key|None, closest: [{key, differences{problem,method,data,finding}}],
   rationale}`. **Any key not in the retrieved set is discarded** (anti-hallucination); a
   `refuted_by` must cite a retrieved key or it is ignored.
6. **Pre-verification scoring**: judge panel (`resolve_panel('judge')`: ≥3 judges, ≥2 families,
   prompts `judge/score_v1..v3` = paraphrased variants) → per judge `{N,S,F,V,C: {value, evidence}}`.
   N is capped at the critic's `n_score` (and 0 if refuted). Aggregate with
   `points.scoring.aggregate_judges` (disagreement > 1 ⇒ needs_human_review).
7. **Create candidates** (`PointService.create_candidate`, idem `<job>:a<attempt>:r<round>:create:<card#>`) with
   scores, `closest_work` as verified `WorkRef`s, provenance (models, prompt refs, queries: the
   card's own queries as sent — never the lookup's any-term query, its broadened retries or the
   semantic search's text, which later verifications would re-send as all-terms keyword queries).
   Cards failing pre-gates are created then immediately archived as negative memory with reason
   (so they are never re-proposed).
8. **Layer 2 — selection**: among all live candidates, rank by
   `composite/100 + c * sqrt(ln(R+1) / (1 + rounds_considered))` (UCB, `c = exploration_c`), pick
   `top_k` ⇒ `enqueue`; others `rounds_unselected += 1`, aged out after
   `candidate_max_unselected_rounds` (negative memory). Verification order: selected > user-added
   > agent; pinned first (`points` priority key).
9. **Verification** of queued points (budget permitting, skipping points with `needs_input` or
   `paused`): see §3. Outcomes go through `PointService.finish_verification`.
10. **Findings memory**: append deterministic lessons (drop reasons, refuting works) —
    `memory.finding_added`.
11. **Progress**: `job.progress` events at every phase change:
    `{round, max_rounds, phase, agents:[{role, activity, activity_key, args}], points_added,
    points_dropped, rounds_completed, idle_rounds, verdict, spent, budget, currency, open_questions}`.
    `phase` is one of the stable keys `PROGRESS_PHASES` (`starting, clarifying, scanning, waiting,
    context, exploring, deduplicating, screening, scoring, selecting, verifying, assessing,
    round_completed, reporting, blocked, paused, done`), rendered by clients as
    `explore.phase.<phase>`. `activity_key` is one of `ACTIVITY_KEYS`, rendered as
    `explore.activity.<activity_key>` with `args`. `activity` is the same text pre-rendered in the
    agent language, kept as a fallback.

End of window ⇒ **report** `direction/reports/<job-id>.md` (new points ranked by composite with
one-line conclusion, dropped points + reasons, cost breakdown by role/stage, open questions) and
`report.generated`. Paused and cancelled explorations get one too (outcome `paused` / `cancelled`;
a job the server cancels while it waits is reported by `report_stopped_job`). The report counts come
from the event log (`report.job_outcome_counts`: points the job created, live or archived since -
below-the-bar archives count as dropped -, candidates it aged out, and the pre-point drops of its
findings memory), so they cover every attempt; the final `job.progress` and `report.generated` carry
the same counters.

**Resuming an interrupted round** (`_round_resume_state`, read inside `explore:settings` so crash
replays of the resumed attempt stay deterministic): a resumed explore attempt (`attempt > 0`, after
a budget pause, user pause or orphan resume) inspects the recorded events of `start_round =
rounds_completed + 1` from earlier attempts (`job.progress` phases and `<job>:a<n>:r<rnd>:*`
idempotency keys — no new event payload fields, so older logs continue the same way):

* **Selection done / verification reached** (`job.progress` phase `verifying` or `assessing` for
  that round, or recorded `:r<rnd>:select:age:`, `:r<rnd>:findings:`, or `:r<rnd>:v:` events):
  skips layer 1 (explorers, screening, scoring, candidate creation) and selection, and continues
  directly with that round's verification queue (queued points, then points left `verifying` by this
  or an ended job), finishes the round (`round_completed`) and proceeds to the next round if
  `max_rounds`, time and budget allow.
* **All candidates created, selection not finished** (`job.progress` phase `selecting` or
  `:r<rnd>:select:enqueue:` without selection completion): skips layer 1 and runs selection +
  verification for that round.
* **Interrupted before all candidates were created** (`context` / `exploring` / `deduplicating` /
  `screening` / `scoring`, or mid-creation): there is no separate LLM cache for unpersisted cards,
  so layer 1 runs again; any candidates already created before the interruption are present in
  `known` / `negative_memory`, so deduplication prevents creating them twice and they remain in the
  job report.
* **Budget exhausted while the panel scores**: cards whose whole panel answered become candidates before
  the job pauses; the others are lost and the round runs again as above.
* **Cancel**: honoured between the paid stages too (steps `r<n>:screen:control`, `r<n>:score:control`; setting
  `stage_cancel`, absent in older recordings). A pause waits until the round's candidates exist, because
  stopping earlier would throw away paid work.
* **Literature watch & `idle_rounds`**: the round-1 literature watch is skipped once round 1 already
  started in an earlier attempt (`watch_done`). Live candidates created in `start_round` by earlier
  attempts (`:r<rnd>:create:<i>` without `:archive`, or round-1 `progress.points_added` for old logs
  without those keys) count towards `new_live`, so a productive interrupted round keeps
  `idle_rounds = 0` on completion.

**Whose opinion a sentence is** (`points/ratings.py`). An action of the user's own (actor kind `user`, but not
`chat`: there the words are the model's) counts. In an imported project the sentences older than the last
`workspace.imported` event count only after the user said "mine" (`workspace.judgement_claimed {mine}`; the
answer can be changed, a further import asks again). Both facts live in the slice `authorship`, which keeps
folding events a rollback voided, so a rollback to before the import does not turn a colleague's sentences into
the user's. A folder copied by hand carries no import event: there Orange cannot tell. "Do not pass on"
(`point.note_withheld {withheld}`) is about everything written about the point until then (`held_back` in
`points/ratings.py` compares the words, not a flag): a new sentence is passed on, and one that was held back is not,
also when it is saved again next to a newly named work, typed once more, or back because a newer sentence was removed.
Only `withheld: false` passes it on. Like the project setting it is undone by a rollback. A kept reason stays whose it was ("never suggest again" alone does not adopt it). When
the user types somebody else's sentence again word for word, `PointService.archive` writes two events, one that
removes it and one with the user's, so that it counts as the user's from then on.

**Blind rating** (`explore/judgement.py`, `PointService.rate`). `next_to_rate` offers the points of the latest
finished exploration that brought new ones: made by an agent, scored under the present rubric, not archived, queued or
being verified, and without an event of the user's own (`touched_by_me`; `point.concluded` is none: a new target
rewrites the conclusions in the name of the user who set it; a verification or revision counts when its
`job.created` has `delegation.via: user`, not when Orange starts it, also after an answer in the inbox). An exploration that created no point, or archived all of
them itself (`point.archived` with its job id in the idempotency key; the report says "no new research points"), takes
no earlier set away. What happens to its points after the run does not matter here: an older set never comes back. At
most 5, in the order of a hash of workspace and point id, so a place says nothing about a score and a reload changes
nothing. Nothing about the set is stored; rated and skipped (`point.rating_skipped`) points are counted in the log.
`BlindCard` is filled field by field; the test `test_every_field_is_shown_or_hidden_on_purpose` stops a new field of
`ResearchPoint` until somebody decides about it.
An answer (`point.rated`, with a snapshot of the rated text and of Orange's view) is blind only with the `ticket` of
that card, `seen_before: false`, and no earlier action of the user on the point; whatever is missing makes it
`picked` or `seen`. The web page (`RatePage.tsx`) asks for nothing under `/points` and does not show the id
before the answer; its box for `seen_before` is ticked in advance from `score_seen` of `ratings/next`. The pages report
the points they have rendered with a score or a conclusion (board, list, point page, every id in an opened report, the
answer next to Orange's view, the open list of ratings) with `POST …/ratings:seen` (`lib/scoresSeen.ts`), and the server
keeps them per project in `~/.orange/scores-seen/<id>.json` (`explore/scores_seen.py`): outside the project, so neither
its history nor an export has them. A browser alone would forget them with every restart of the server, which takes a
new port; its `localStorage` only tells another open tab at once. The record starts when a server first opens the
project (`start_record`). A point created before is `unknown`, and the page asks instead of assuming. `point.*` events do not refresh `ratings/next`. The ticket is no
secret: it guards against a client that forgets the rule, not against a user who wants to cheat. The open page still
receives the event stream of the project, so when an exploration verifies the same point meanwhile, its verdict arrives
there; the page shows nothing of it and the answer counts as blind (a verification the user starts is an action of
theirs, so the answer is `picked`). `judgement_table` counts the first blind answer
per point by Orange's conclusion at that time; a later change does not move it, which web and CLI say under the table.
It reports counts only: a test repeated after every rating would claim agreement or disagreement by chance too often.

Two rules of the loop follow a rating, without a model call and independent of `use_my_reasons`:
`_select_candidates` passes over a candidate the user rated "not worth it" unless it is pinned, and
`PointService.age_candidates` leaves one rated "worth a week" alone, like a pinned one.

**Own version of an explorer prompt** in `.orange/prompts`: it must declare and use `researcher_notes`. Without
it the override is skipped and recorded in `PromptRegistry.problems`, as for any other variable.

## 3. Verification (depths)

* **quick** (node 1): broader literature scan (`pipelines.verify_literature`: the explorer's queries —
  or, for a point with no query in the **retrieval language**, the `literature_scout/search_terms`
  keyword queries of step `<tag>:terms` when `[literature] query_expansion` is on and the role is routed
  (decided in the `verify:settings` step, so older runs replay without the step; the finish step stores
  them as the point's `provenance.search_queries`) — extra queries from the card,
  closest works' titles, then `novelty_lookup` as in the screen; `docs/dev/NOVELTY-RETRIEVAL.md`) +
  novelty re-check and **reasoning verification**. Two model families independently list defects,
  arguments, counterexamples and an upgrade experiment in `<tag>:reason:<k>` (`judge.reasoning_review`).
  Fewer than two responding families abort the pass and return the point to the queue. These calls and
  the second opinions get ten minutes instead of five (`MAX_CALL_S`), since the answers are long.
  * `points.review_rule` requires a proof for a fatal claim: a quote found in the title or abstract of a
    listed work (12 characters, 6 for CJK), or a counterexample marked `defeats` that the claim contains,
    however short the rest is; without either, a written proof (40 characters, 20 for mainly CJK text).
    A claim of earlier work always needs the key and the quote. Quotation marks around and inside the
    quote, its final punctuation
    and brackets around the key do not matter, and the quote is compared before unlisted keys are
    removed from the texts. Unsupported claims go on the to-do list. A worked
    premise objection still goes to a checker after removal of an invalid source. Every counterexample
    marked `defeats` that says something, short or long, becomes a premise objection of its own unless a
    claim that is going to be checked is that case or contains it word for word and the case is written out
    (the length of a written proof): a few words can stand in a claim that says something else. Otherwise
    it is sent twice, which only costs lines in the same call. A `narrows` case can add a wording fix.
    A case labelled harmless remains visible but can slip through. Only the first 400 characters
    of each abstract are available.
  * Identical normalised statements merge, whichever comes first, when one of the two adds nothing but a
    repair. Another proof or source, or another kind at the same severity, keeps its own entry, so that
    no proof is lost and another family checks each fatal one. Different
    wording for the same fault can count twice.
    Two families independently identifying the same earlier work with matching quotes
    confirm it without an extra call. Otherwise, when there are claims, `<tag>:check:cancel` checks
    cancellation before `<tag>:check:<k>` (`judge.defect_check`). One short, blinded call per raising
    family goes to another panel family, preferring a non-author and avoiding co-raisers if possible.
    A two-family panel may need a card author to check. Each call checks up to eight claims
    (`Claim n of m`, their own text behind `|`). Excess claims stay unresolved. An answer with a number
    outside the batch makes the whole answer unusable. Quick and standard add at most two calls per pass, deep three.
  * A confirmed fatal defect takes priority. A disputed or repairable claim becomes a to-do item
    with both reasons. A missing, conflicting, insufficient or failed answer leaves the claim
    unresolved. Budget exhaustion interrupts the pass before any partial verdict is stored.
    A retry repeats the pass. Each actual provider attempt is metered, including a retry of an
    unfinished step. `point.fix_marked` changes the open count only, never ranking or outcome. It is
    refused (`busy`) while the point is queued or being verified.
  * A revised card that was not checked again (`revision_unchecked`: cancelled after the revision)
    returns to its earlier status with the revision kept. A verified point then loses the "no fatal
    flaw" label and cannot be selected (`revision_pending`) until a verification covers the new text.
  * A check stores the digest of the card text it judged (`reasoning_check.card_digest`, from the snapshot
    the reviewers were shown): problem, hypothesis, method, claimed contribution, the plan of the
    minimal experiment, its success and stop criteria, and the datasets. Title, motivation and risks are
    left out, spaces do not count. `check_outdated(point)` compares it with the card, so it does not
    matter how or when the text changed (a revision, an edit while the point was queued or being
    verified, a synced point.md), and going back to the judged text makes the check current again and
    takes back the stale reason `edited_after_verification` (`edit_undone`; other reasons stay). A
    verification by experiment writes no reasoning check, so the stored one stays as old as it was. Stale
    flags play no part, except for checks under the earlier rule, which have no digest.
  * With an outdated check every surface then says that the check belongs to an earlier text, leaves out "no fatal flaw", and the
    conclusion's next step is `verify_again` (a verdict by experiment stands and is not concerned).
    After an edit by the user the point can still be selected. A job whose card changed while the
    reviewers worked records no "no fatal flaw" finding.
    A queued or running point with a stored check says that this is the last finished one.
  * `severity` and `effect` are required in a reviewer's answer, so an answer without them is asked for
    again. A defect without a statement is named by its proof, repair or quote.
  * A quote is compared with the title and abstract as shown to the reviewer (`fence`) and without markup,
    ignoring the kind of dash, quotation marks, spaces and invisible characters.
  * Verify and explore record `review_rule = "defects-1"` in settings. Earlier recordings without
    this key use `judge.reasoning_verify`, its original schema and steps, and the old unanimity rule
    (a split is inconclusive). Earlier verdicts stay in place without a stale flag. The user can
    request a recheck. A resumed job reads current settings for remaining points.

  The **retrieval language** (plan §5.13, `orange_core.literature.language`) is recorded in the settings
  step (`retrieval_language`, derived from the language settings + enabled sources; `"en"` for the
  built-in international sources). The scout call writes its queries in it; `verify_queries` /
  `build_queries` leave CJK terms out when it is `"en"`, so a Chinese-only idea still gets English
  keyword queries. The direction scan (`_scan`) likewise asks the scout when the direction text yields
  no retrieval-language term. Otherwise `build_queries` falls back to all terms.
* **standard**: the same as quick for now (there is no experiment runner, so standard verifies by
  reasoning and records the reason `mve_fallback_reasoning`), plus **post-review revision** below when
  `[points] revise_after_review = true`. It does not run seeds or ablations.
* **deep**: standard + a third family for reasoning verification (the verifiers are the first
  distinct families of the judge panel: 2 for quick/standard, 3 for deep) and venue fit for every
  target with the panel's models as extra assessors.
* **Post-review revision** (never of a card whose text the user edited, `_user_edited`;
  `[points] revise_after_review = true`, read in `_verification_settings`;
  absent in older recordings ⇒ off): when reasoning verification runs at `standard` or `deep` depth
  and the result is failed or undecided for an **agent-proposed** point that passed every hard gate (novelty not
  refuted, `N >= 2`, `F >= 2`, no ethics block) and has no valid recorded experiment evidence, Orange
  revises the card **once** (not when every open claim is open only because its second-opinion call
  failed: an outage rewrites nothing) (`<tag>:revise`, role `explorer`, prompt `explorer.revise_card`, budget
  stage `verify`, blinded fatal and unsettled claims, open fixes, both reasons and repairs, retrieved works, upgrade
  experiment, project limits). A `give_up`, LLM error, or empty/unchanged (`problem` / `hypothesis` /
  `method`) answer leaves the first verdict standing unchanged. Otherwise `<tag>:revise:apply` stores
  the changed fields, updated provenance and a `PointRevision` audit entry (`previous`, first
  `reviews`, `check`, `changes`, `model`, `ts`, reducer-filled `seq`) through `PointService.update_fields`
  while refreshing `evidence_stamp`, and runs a fresh second pass (`<tag>:rev1:lit`, `:critic`,
  `:screen`, fresh judge panel `:judge:0..2`, and `:reason:0..k` by the same families with neither the
  first reviews nor any mention of a revision). The second pass is final and goes through normal
  classification, venue assessment and finish. If the budget stops between `<tag>:revise:apply` and
  finish, `revision_pending(point)` (`revisions[-1].seq > last finish_verify seq`) ensures the next
  attempt verifies the revised card with a fresh judge panel and does not revise a second time.
  **On demand**: `orange point verify <pid> --revise` (`POST …/points:verify {revise: true}`,
  `VerifyParams.revise`) starts directly with `<tag>:revise` from stored reviews for an eligible
  `rejected` / `inconclusive` / `below_bar` agent point with a failed review or open fix, or a
  `verified` agent point with an open fix. User points, hard-gate failures and valid experiment
  evidence still preclude revision. Completed items are omitted. An unusable revision restores
  the prior verdict and the `stale` reasons that queuing had cleared; if the check is outdated, no "no
  fatal flaw" finding is added. A usable one gets a fresh check and may finish lower.
* Gates and outcome follow `points.scoring.classify_verification`. Hard gates and experiment evidence
  retain priority. A confirmed fatal claim means `rejected` (`reasoning_fatal`). Otherwise an unresolved
  claim means `inconclusive` (`reasoning_undecided`). With neither, the venue step runs without the
  defects and the save rule gives `below_bar` or `verified` (`reasoning_no_fatal`). The latter means
  “No fatal flaw found by reasoning” with the open fix count. The upgrade experiment is recorded.
  Two more rules in code: verified but every venue assessment failed ⇒ `inconclusive`
  (`venue_assessment_failed`); verified without an `upgrade_experiment` ⇒ `inconclusive`
  (`upgrade_experiment_missing`). Non-quick depths add the reason `mve_fallback_reasoning`.
* Venue assessment runs only for a provisionally verified point with configured targets (or a venue of
  its own, below), one step per target (`venues.assess_point`), in priority order (primary → secondary →
  fallback). **quick / standard** stop as soon as the save rule (`venues.save_threshold` on any target,
  plan §5.4) is met. **deep** assesses every target. Verdicts are recorded with
  `PointService.record_venue_verdicts`; the conclusion comes from `points.scoring.build_conclusion`.
  A venue the user gave with the point (`user_inputs.venue`, the snapshot's `venue`) that has a profile
  is assessed first (step `<tag>:user_venue`, then `<tag>:venue:0`; settings key `assess_user_venue`,
  absent in runs recorded before it existed, which keep their step sequence). When it is one of the
  configured targets (`same_target`), that target moves to the front and keeps its say in the save rule
  (settings key `user_venue_first`; runs recorded before it assess the targets in priority order). A
  venue that is not a configured target has its verdict recorded with the others but takes no part in
  the save rule: the early stop of quick /
  standard, `below_bar` and `venue_assessment_failed` consider the configured targets only, and without
  configured targets the point is kept as before (a failed assessment of the user's venue only adds a
  `venue_failed` finding).
  Each assessment computes the scope similarity first (`venues.similarity`, no step of its own: it runs
  inside the `<tag>:venue:<j>` step and is part of its recorded result; its OpenAlex requests are one
  `budget.literature_used` of stage `venue_assess`).
* **Card drafts** (`orange_core/explore/drafting.py`, job kind `draft`, plan §5.2.1): a point the
  user adds with `draft: true` (CLI default, web) is created as `draft` with `DraftInfo` and is never
  verified (`plan_transition` refuses `request_verify` with reason `not_confirmed`; the verify pipeline
  skips any point that is not queued). Per point the job runs `d<k>:<pid>:check`, `:refs` (`references.resolve_references`: identifiers verified through the
  literature registry, titles searched by keywords, PDFs read locally with hidden text stripped; the
  DOI / arXiv id on pages 1–2 is cross-checked against the title, else a title lookup; results are
  recorded as `UserInputs.references`, a resolved work becomes `closest_work` when that is empty;
  an identifier no enabled source can check — `identifier_uncheckable` (a PMID without Europe PMC, an
  OpenReview id, which needs a title, an OpenAlex id without OpenAlex) or `unverifiable_registry` — is
  status `unverifiable`, not `not_found`; `identifier_uncheckable` is looked up again by the next draft or
  verification (the source may have been enabled since; `references.pending_references`), like a failed
  lookup (`error`, also a work whose DOI registry could not be reached: `doi_unconfirmed` reason `error`),
  `unverifiable_registry` is not; an OpenAlex id is resolved through OpenAlex, then verified with
  `verify_reference` through the identifiers its record lists — DOI cross-check and retraction check
  included — or its title),
  `:load`, then `explorer/complete_card` (v3: the whole card; its `papers` variable holds the resolved
  references — key, title, year, venue, abstract — and the PDFs' visible text in `<pdf name="…">` blocks,
  data only), `:assume` when the card lists sourced assumptions (`_assume_in_draft`, §4: recorded, or
  asked with stage `draft.complete_card`; a blocking one makes the draft wait like `NeedsInput`) and
  `:fill` (`_fill_draft`: only empty fields, the title only while it is still the one derived from
  the idea; `DraftInfo.completed`). `NeedsInput` ⇒ a blocking question with stage `draft.complete_card`
  (finding `draft_needs_input`); the answer route starts a new `draft` job for a draft that is still waiting
  (`DraftInfo.completed` false) and whose blocking questions are all answered — an answer to a
  non-blocking question of a completed draft (a refused `wording` / `ordering` / `default_param`
  assumption) starts none, since a redraft fills only empty fields. A failed call ⇒ `DraftInfo.error = draft_failed`, budget ⇒ `budget`.
  `POST …/points:import` first runs `import:read` / `import:extract` (`explorer/extract_points`, at most
  `max_points` ≤ 30 ideas; the source is untrusted data and reaches the prompt HTML-escaped — like the
  PDF excerpts of `complete_card` — so its text cannot close the `<source>` block; the text the model
  copies is unescaped again; a paper id is kept only when it occurs in the source text) /
  `import:dedupe` (title + idea similarity against every point incl. archived, and between the
  extracted ideas: `file:<n>`) / `import:create` (one transaction, idempotency key
  `<job>:import:<n>`, `ImportOrigin` on the point; a PDF source is attached to each created point;
  the job keeps a `PdfCache` (`explore.references`, by path + SHA-256), so that PDF is parsed once —
  in `import:read` — and identified once — in the first draft's `:refs` — not once per point; a
  failed lookup is not cached, a resumed job starts with an empty cache);
  `import:done` makes a resumed job skip the creation. `confirm_draft` (route `POST …/confirm`)
  moves `draft` → `unverified`, cancels the draft's open questions and queues the point with reason
  `verify_mode_auto` in auto mode.
* **User-added points**: if hypothesis/method are empty, a `explorer/complete_card` step drafts
  them; references not resolved yet (snapshot key `unresolved_refs`, e.g. a point added with
  `draft: false`) are resolved first (`<tag>:refs`, then `<tag>:filled`; old snapshots without the
  key keep their earlier step names, DBOS replay). The snapshot also carries `references` (keys of the
  user's resolved works, ≤ 5: `_card_literature` fetches them and puts them first in the candidate pool,
  so the novelty critic and the judges see them; a key no enabled service looks up by id — an
  `openreview:` work found by its title — raises `LookupUnsupported` and is taken from the verified
  `WorkRef` in `user_inputs.references` instead) and `venue` (the user's venue resolved to its profile id
  when the registry knows it, else `null`: the `<tag>:user_venue` step above assesses it first and records
  its verdict, without a say in the save rule); missing key info ⇒ `NeedsInput` ⇒ point-level blocking question (point gets
  `needs_input`, job continues with other points; the point is retried in a later round after
  the answer, whose text is added to its context). A verify job does not wait for such a question:
  when it is answered after the asking job ended and no exploration is active, the answer route
  starts a new `verify` job for the point.
* **Re-checks**. A concluded point (verified, below_bar, rejected) may return to the queue when
  flagged `stale` (direction changed, point.md edited and synced, target ids changed, a verification
  setting changed or the literature watch found a collision). The `recheck` action also accepts a
  verdict under the earlier rule, an outdated reasoning check that decides the point (no valid
  experiment), a pending revision or an eligible explicit revision request.
  Otherwise it is refused with reason `not_stale`.
  Queuing a point for a verification clears `stale`; an edit while it is verified sets it again.

* **`verify_mode = "auto"`**: `PointService.add_user_point` queues a new user point with the
  transition reason `verify_mode_auto`. Only that reason makes the server's `AutoVerifier` start a
  `verify` job (debounced, one job for points added together; nothing while an exploration is
  active, nothing for points already held by an active verify job). Code that queues user points by
  itself in auto mode must use the same reason; a user's own `verify` action starts its job through
  the route and must not use it.
* **Re-scoring** (`rescore_pipeline`, job kind `rescore`): for points whose scores use an older
  `RUBRIC_VERSION` (`is_legacy`): literature search, novelty screen and the judge panel again, then
  `record_scores` with the current rubric. Status, verdicts and evidence type are untouched. Legacy
  scores are never reused: `_load_point` sets `has_pre_scores` false for them, so a verification
  judges such a point afresh.
  The estimate (`explore/rescore.py`) uses the median ledger cost per role of this project (catalog
  prices for a typical call otherwise; `basis` says which) times the calls per point.
* **Fine assessment** (`assess_pipeline`, job kind `assess`, helpers `explore/assess_job.py`; plan D11a
  option C): for verified / below_bar / inconclusive / selected / in-progress / completed points with
  current-rubric scores. Steps: `assess:settings`, `assess:panel` (the judge panel, `[]` when unrouted),
  then per point `a<k>:control`, `a<k>:<pid>:load` (re-checks the status, resolves the targets: the named
  ones, else primary venue → the point's own venue → configured targets), and per target
  `a<k>:<pid>:venue:<j>` (the panel's models join the `venue_assessor` models) and
  `a<k>:<pid>:record:<j>` (idempotency key `<job>:a<n>:a<k>:<pid>:record:<target id>`). Verdicts only: no
  status, score or conclusion changes. A point's own budget stops only that point (`budget` for its
  remaining targets, a `point_budget` finding); a job or project budget pauses the job. **Resume**: a
  resumed job (user pause, budget pause, orphan resume: a new workflow, attempt + 1) does not assess a
  target again whose verdict an earlier attempt of the same job recorded (`load` looks the record keys of
  the earlier attempts up): its outcome is the recorded level, with no new call, charge, event or finding;
  failed targets and targets not reached are assessed. Outcomes per point and target: a level,
  `skipped:<reason>`, `failed:<error>`, `budget`. Started by `POST …/points:assess`, `orange point assess`,
  the web, and the server's `AutoAssessor` after a select (`trigger: "selected"`) when the primary venue
  has a profile of its own (`venue/…`; a tier primary target gets no automatic fine pass, reason
  `tier_target`) and the point can be assessed (else the reason is the skip reason, e.g.
  `legacy_scores`).

**Recorded experiment evidence** (`docs/dev/EVIDENCE.md`). When it is valid and passing, verification makes no
reasoning calls and classifies with evidence type `experiment` and the user's rigor answers (the save rule still
applies). When recorded but not passing, the reasoning path runs; E = 0 rejects for every evidence kind. The `begin`
step takes the evidence snapshot. If the evidence becomes invalid during the job, a verification that needed it ends
`inconclusive` (`evidence_run_void` / `evidence_card_changed`) and the job's venue verdicts are not stored.

## 4. Questions & waiting

* Agents may return `NeedsInput` only where `allow_needs_input=True` (clarifier, complete_card,
  verification). The blocking decision is `questions.rules.is_blocking` — never the model's.
* Point-level questions never block the job; direction-level (scope) questions block it via
  `ctx.wait_for_answer(qid)` (DBOS.recv in production).
* Non-blocking assumptions require a basis (`QuestionService.record_assumption`), else a question.
* **Sourced assumptions from `explorer.complete_card`** (prompt v3). This is the only producer.
  When drafting the card of a user-added point (the `draft` job) or completing one at verification,
  it may propose wording, ordering or cheap-to-revert default parameters. Other agents ask questions, which the code can mark non-blocking under `balanced`.
  Further producers may be added later. The card may list
  `assumptions: [{text, category, basis_kind, basis_ref, question, options}]` (`SourcedAssumption`,
  `runtime_api.py`). `_record_card_assumptions` checks each basis in code, failing closed
  (`_basis_checked`: `paper` ∈ the papers the call was given — `paper_bases`: what the user listed,
  the keys of the works their references resolved to and the closest works —, `config` an existing `orange.toml` key
  via `config_key_exists`, `user_note` a source of the project briefing, `prior_answer` an answered
  question), then `QuestionService.assume_or_ask` records it (idempotent per index) or asks its
  question (blocking by the code rule). The point's detail lists them (`assumptions`); the finding
  `explore.finding.assumption` reports each in the job report. `docs/dev/PRIVACY.md` §6.
* **Job contracts**: every job carries acceptance criteria and, when completed, failed or cancelled, a verification
  receipt checked against the workspace (`orange_core/explore/acceptance.py`; `ARCHITECTURE.md` §6
  "Job contracts"). A check is a fact of the workspace, never a model judgement; adding a job kind
  means adding its criteria (the test `test_every_kind_has_criteria_with_a_check_and_a_label`).

## 5. Budget, cost, failure

* All LLM calls go through `MeteredRuntime`; `BudgetExceeded` ⇒ job pauses (`job.state_changed
  paused`, reason budget) and can be resumed after `budget.raised` (a resume while the job or
  project budget is still used up is refused: `jobs.budget_exhausted`).
* **Per-point budget** (`[budget] per_point_verify`): a `BudgetExceeded` whose `details.scope` is
  `point` with this point's id (`point_budget_exhausted`) pauses only that point — `set_flag paused`
  with reason `budget` (`PointFlags.paused_reason`) — and the job carries on with the others. A
  `resume` of such a point is refused while its budget is used up (`budget.point_exhausted`);
  `budget.raised` for the point lifts the pause (`resumed_points`).
* LLM / HTTP failures inside a step are retried by the step wrapper (bounded); a point whose
  verification fails 3 times gets the `failed` flag.
* Every step that writes events passes an idempotency key `<job_id>:a<attempt>:<step>[:<item>]`
  (`_Run.idem`). `<step>` embeds the round (`r3`), the point id and the item index, and `attempt`
  is the number of resumes of the job. A step that runs twice writes its events once, and a
  resumed attempt never collides with keys of an earlier one. On resume, explore derives how far
  the interrupted round got from recorded events inside `explore:settings` (§2 "Resuming an
  interrupted round"), so a crash replay of the resumed attempt takes the identical step sequence;
  work before candidate creation (explorers, screening, scoring) is only repeated when the round
  stopped before all of its candidates were created (or, for an individual point whose verification
  aborted mid-way, that point's verification runs again).

## 6. Determinism checklist (DBOS)

No clock/random/I-O outside `ctx.step`; step outputs are JSON (`model_dump(mode="json")`); the
order of `ctx.step` calls depends only on previous step results; parallel steps are started in a
fixed order (`asyncio.gather` over a list of *single* steps built deterministically, never over
multi-step coroutines); step names are unique within a run.

Granularity: **each `AgentCall` is exactly one step** (`_Run.llm` → `ctx.step(name, _llm_step, …)`;
the step builds the call, runs it through the metered runtime and retries a runtime failure once).
A finished model call is never paid twice after a crash, and an interrupted one is re-run from
scratch. pydantic-ai's `DBOSAgent` is
deprecated, and `DBOSDurability` is not used for these pipelines (ARCHITECTURE §6). AskUser cannot
be used inside a DBOS workflow, so every question goes through the inbox: it is created in a step,
and the pipeline waits with `ctx.wait_for_answer` (`DBOS.recv`).

## 7. Demo mode

`ORANGE_RUNTIME=demo` (server start-up) swaps the services of every job for
`orange_core.explore.demo`:

* `build_demo_runtime()`: a `FakeRuntime` that dispatches on each call's `prompt_ref` and derives a
  deterministic, hash-based output from the rendered prompt;
* `demo_app_config()`: every explore role routed to demo model ids from distinct families, with a
  valid 3-member judge panel, so routing and panel rules still run;
* `demo_literature()`: an offline `LiteratureService` over the repository's literature fixtures,
  or a small embedded list of well-known papers when the fixtures are absent (installed wheel).

The whole flow (analyze → scan → scope question → rounds → verification → venue fit → report)
then runs without keys or network. Everything model-written is tagged `[DEMO]`. Costs are still
metered with demo prices, so budget pauses can be exercised. `ORANGE_DEMO_LATENCY_S` slows every
call (crash-recovery tests).
