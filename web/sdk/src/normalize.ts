/**
 * Defensive normalisation of server payloads into the shapes the UI renders.
 *
 * The UI is built against the core Pydantic models (orange_core/points/model.py, shared_types.py),
 * but the server is developed concurrently: list rows may arrive as core `PointSummary` (flat
 * flags, bare conclusion, `primary_score`, `best_target`/`best_level`) or as full points, and older
 * shapes (string actors, string resources, `{reason, next_step}` conclusions) must not crash a
 * page. Everything here is pure and tolerant: unknown or missing fields get safe defaults.
 */
import {
  RIGOR_ITEMS,
  SCORE_DIMENSIONS,
  type CardConclusion,
  type ClosestWork,
  type ConclusionValue,
  type DraftInfo,
  type ReferenceResolution,
  type ReferenceStatus,
  type UserInputs,
  type DimensionScore,
  type EventActor,
  type ExperimentEvidence,
  type HistoryEntry,
  type PointFlags,
  type PointAssumption,
  type PointOrigin,
  type PointRating,
  type PointRevision,
  type PointStage,
  type PointStatus,
  type ReasoningCheck,
  type ReasoningReview,
  type ResearchPoint,
  type Resources,
  type Rigor,
  type JudgmentRecord,
  type ScoreReview,
  type VenueFit,
  type VenueLevel,
  type VerdictNote,
  type EvidenceType,
  type CurveSeries,
  type LedgerItem,
  type LedgerResponse,
  type PaperValue,
  type PaperValuesView,
  type RunCurves,
  type RunDetail,
} from './types';

type Raw = Record<string, unknown>;

const isObj = (v: unknown): v is Raw => typeof v === 'object' && v !== null && !Array.isArray(v);
const str = (v: unknown, fallback = ''): string => (typeof v === 'string' ? v : fallback);
const strOrNull = (v: unknown): string | null => (typeof v === 'string' && v !== '' ? v : null);
const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);
const bool = (v: unknown): boolean => v === true;
const arr = <T = unknown>(v: unknown): T[] => (Array.isArray(v) ? (v as T[]) : []);
const strings = (v: unknown): string[] => arr(v).filter((x): x is string => typeof x === 'string');

/** Board / list row: the union of what core `PointSummary` and a full point can tell us. */
export interface PointRow {
  id: string;
  slug: string;
  title: string;
  origin: PointOrigin;
  status: PointStatus;
  stage: PointStage | null;
  evidence_type: EvidenceType | null;
  open_fixes: number | null | undefined;
  earlier_review_rule: boolean | undefined;
  conclusion: ConclusionValue | null;
  /** 0–100 composite for the primary target (`primary_score`). */
  composite: number | null;
  primary_target: string | null;
  /** Highest target reached. */
  best: { target_id: string; level: VenueLevel } | null;
  /** Scored under an older rubric: marked, ranked after current scores. */
  legacy_scores: boolean;
  /** Hard gates pass (null = unknown). */
  passes_gates: boolean | null;
  needs_human_review: boolean;
  /** Latest card revision waits for its verification (from the server). */
  revision_pending: boolean;
  /** The card's text was changed after its last check, by a revision or by the user (from the server). */
  check_outdated: boolean;
  flags: PointFlags;
  cost_usd: number;
  pinned: boolean;
  revision: number;
  created_at: string | null;
  updated_at: string | null;
}

export function normalizeFlags(raw: Raw): PointFlags {
  const f = isObj(raw.flags) ? raw.flags : raw;
  const blocking = strings(f.open_blocking_questions);
  return {
    needs_input: bool(f.needs_input) || blocking.length > 0,
    paused: bool(f.paused),
    failed: bool(f.failed),
    stale: bool(f.stale),
    open_blocking_questions: blocking,
    stale_reasons: strings(f.stale_reasons),
    paused_reason: strOrNull(f.paused_reason),
  };
}

function conclusionValue(v: unknown): ConclusionValue | null {
  const value = isObj(v) ? v.value : v;
  return value === 'recommend' || value === 'doable_with_gaps' || value === 'not_recommended' || value === 'not_assessed' ? value : null;
}

/** First `meets`, else first `borderline` (target order). */
function bestFromFits(fits: VenueFit[]): { target_id: string; level: VenueLevel } | null {
  const hit = fits.find((f) => f.level === 'meets') ?? fits.find((f) => f.level === 'borderline');
  return hit ? { target_id: hit.target_id, level: hit.level } : null;
}

function anyNeedsReview(scores: unknown): boolean {
  if (!isObj(scores)) return false;
  return Object.values(scores).some((s) => isObj(s) && s.needs_human_review === true);
}

/** Accepts a core `PointSummary`, a full `ResearchPoint`, or anything in between. */
export function toPointRow(input: unknown): PointRow {
  const raw: Raw = isObj(input) ? input : {};
  const outdated = strings(raw.outdated_verdicts);
  const fits = (arr(raw.venue_fit).filter(isObj) as unknown as VenueFit[]).filter((f) => !outdated.includes(f.target_id));
  const bestTarget = strOrNull(raw.best_target);
  const highest = isObj(raw.highest_target) ? raw.highest_target : null;
  const best = bestTarget
    ? { target_id: bestTarget, level: (str(raw.best_level, 'borderline') as VenueLevel) }
    : highest && typeof highest.target_id === 'string'
      ? { target_id: highest.target_id, level: str(highest.level, 'borderline') as VenueLevel }
      : bestFromFits(fits);
  return {
    id: str(raw.id),
    slug: str(raw.slug),
    title: str(raw.title, str(raw.id)),
    origin: raw.origin === 'user' ? 'user' : 'agent',
    status: str(raw.status, 'candidate') as PointStatus,
    stage: (strOrNull(raw.stage) as PointStage | null) ?? null,
    evidence_type: (strOrNull(raw.evidence_type) as EvidenceType | null) ?? null,
    open_fixes: raw.open_fixes === null ? null : num(raw.open_fixes),
    earlier_review_rule: raw.earlier_review_rule === undefined ? undefined : bool(raw.earlier_review_rule),
    conclusion: conclusionValue(raw.conclusion),
    composite: num(raw.primary_score) ?? num(raw.composite),
    primary_target: strOrNull(raw.primary_target) ?? strOrNull(raw.primary_venue),
    best,
    legacy_scores: bool(raw.legacy_scores) || bool(raw.rubric_outdated),
    passes_gates: typeof raw.passes_gates === 'boolean' ? raw.passes_gates : null,
    needs_human_review: bool(raw.needs_human_review) || anyNeedsReview(raw.scores),
    revision_pending: bool(raw.revision_pending),
    check_outdated: bool(raw.check_outdated),
    flags: normalizeFlags(raw),
    cost_usd: num(raw.cost_usd) ?? 0,
    pinned: bool(raw.pinned),
    revision: num(raw.revision) ?? 0,
    created_at: strOrNull(raw.created_at),
    updated_at: strOrNull(raw.updated_at),
  };
}

/** Core `Actor {kind, id}`; tolerates legacy `"user:web"` / `"system"` strings. */
export function normalizeActor(v: unknown): EventActor {
  if (isObj(v) && typeof v.id === 'string') {
    const kind = v.kind === 'user' || v.kind === 'agent' || v.kind === 'system' ? v.kind : 'system';
    return { kind, id: v.id };
  }
  if (typeof v === 'string') {
    const [kind, id] = v.split(':', 2);
    if (kind === 'user' || kind === 'agent' || kind === 'system') return { kind, id: id ?? kind };
    return { kind: 'system', id: v };
  }
  return { kind: 'system', id: 'orange' };
}

function normalizeResources(v: unknown): Resources {
  if (typeof v === 'string') return { datasets: [], compute: v, est_cost_cny: null };
  const r: Raw = isObj(v) ? v : {};
  return { datasets: strings(r.datasets), compute: str(r.compute), est_cost_cny: num(r.est_cost_cny) };
}

function normalizeConclusion(v: unknown): CardConclusion | null {
  if (!isObj(v)) return null;
  const value = conclusionValue(v);
  if (!value) return null;
  const args: Record<string, string | number> = {};
  if (isObj(v.args)) {
    for (const [k, a] of Object.entries(v.args)) if (typeof a === 'string' || typeof a === 'number') args[k] = a;
  }
  // Legacy `{reason, next_step}` free text is kept as the note.
  const legacy = [str(v.reason), str(v.next_step)].filter(Boolean).join(' ');
  return {
    value,
    reason_key: str(v.reason_key),
    next_step_key: str(v.next_step_key),
    args,
    note: strOrNull(v.note) ?? (legacy || null),
  };
}

function normalizeScores(v: unknown): Partial<Record<(typeof SCORE_DIMENSIONS)[number], DimensionScore>> {
  const out: Partial<Record<(typeof SCORE_DIMENSIONS)[number], DimensionScore>> = {};
  if (!isObj(v)) return out;
  for (const d of SCORE_DIMENSIONS) {
    const s = v[d];
    if (!isObj(s)) continue;
    out[d] = {
      value: num(s.value),
      evidence: strings(s.evidence),
      judges: arr(s.judges).filter(isObj).map((j) => ({
        model: str(j.model),
        family: str(j.family),
        value: num(j.value) ?? 0,
        rationale: strOrNull(j.rationale),
      })),
      disagreement: num(s.disagreement),
      needs_human_review: bool(s.needs_human_review),
      human_review: normalizeScoreReview(s.human_review),
    };
  }
  return out;
}

function normalizeScoreReview(v: unknown): ScoreReview | null {
  if (!isObj(v)) return null;
  const value = num(v.value);
  if (value === null) return null;
  return {
    value,
    previous_value: num(v.previous_value) ?? value,
    note: str(v.note),
    actor: normalizeActor(v.actor),
    ts: str(v.ts),
  };
}

function normalizeReasoningReviews(input: unknown): ReasoningReview[] {
  return arr(input)
    .filter(isObj)
    .map((r) => ({
      model: str(r.model),
      family: str(r.family),
      passed: bool(r.passed),
      rationale: str(r.rationale),
    }));
}

function normalizeReasoningCheck(input: unknown): ReasoningCheck | null {
  if (!isObj(input)) return null;
  const outcome = input.outcome === 'passed' || input.outcome === 'failed' ? input.outcome : 'undecided';
  return {
    rule: str(input.rule, 'defects-1'),
    outcome,
    defects: arr(input.defects)
      .filter(isObj)
      .map((d) => {
        const rawCheck = isObj(d.check) ? d.check : null;
        const verdict =
          rawCheck?.verdict === 'holds' ||
          rawCheck?.verdict === 'does_not_hold' ||
          rawCheck?.verdict === 'repairable' ||
          rawCheck?.verdict === 'failed'
            ? rawCheck.verdict
            : 'cannot_tell';
        return {
          id: str(d.id),
          severity: d.severity === 'fatal' ? ('fatal' as const) : ('fixable' as const),
          kind: str(d.kind, 'other'),
          statement: str(d.statement),
          proof: str(d.proof),
          work_key: str(d.work_key),
          quote: str(d.quote),
          repair: str(d.repair),
          raised_by: strings(d.raised_by),
          note: str(d.note),
          check: rawCheck
            ? {
                model: str(rawCheck.model),
                family: str(rawCheck.family),
                verdict,
                reasoning: str(rawCheck.reasoning),
                repair: str(rawCheck.repair),
              }
            : null,
          state: d.state === 'fatal' || d.state === 'undecided' ? d.state : ('todo' as const),
          done: bool(d.done),
        };
      }),
    counterexamples: arr(input.counterexamples)
      .filter(isObj)
      .map((c) => ({
        family: str(c.family),
        case: str(c.case),
        effect: c.effect === 'defeats' || c.effect === 'narrows' ? c.effect : ('harmless' as const),
      })),
  };
}

function composites(v: unknown): Record<string, number | null> {
  if (!isObj(v)) return {};
  return Object.fromEntries(Object.entries(v).map(([k, x]) => [k, num(x)]));
}

function normalizeRigor(v: unknown): Partial<Rigor> {
  const out: Partial<Rigor> = {};
  if (!isObj(v)) return out;
  for (const item of RIGOR_ITEMS) {
    const x = v[item];
    out[item] = typeof x === 'boolean' ? x : null;
  }
  return out;
}

function normalizeHistory(v: unknown): HistoryEntry[] {
  return arr(v)
    .filter(isObj)
    .map((h) => ({
      from: (strOrNull(h.from) ?? strOrNull(h.from_)) as PointStatus | null,
      to: strOrNull(h.to) as PointStatus | null,
      action: str(h.action),
      actor: normalizeActor(h.actor),
      reason: strOrNull(h.reason),
      ts: str(h.ts),
      stage: strOrNull(h.stage) as PointStage | null,
      seq: num(h.seq),
    }));
}

/** GET /points/{pid}: fill defaults and coerce legacy shapes so no renderer can crash. */
export function normalizePoint(input: unknown): ResearchPoint {
  const raw: Raw = isObj(input) ? input : {};
  const validation: Raw = isObj(raw.validation) ? raw.validation : {};
  const kind = validation.kind === 'experiment' || validation.kind === 'reasoning' ? validation.kind : 'undecided';
  return {
    id: str(raw.id),
    slug: str(raw.slug),
    origin: raw.origin === 'user' ? 'user' : 'agent',
    title: str(raw.title, str(raw.id)),
    problem: strOrNull(raw.problem),
    hypothesis: strOrNull(raw.hypothesis),
    motivation: strOrNull(raw.motivation),
    closest_work: arr(raw.closest_work)
      .filter(isObj)
      .map((w) => ({
        key: str(w.key),
        title: str(w.title, str(w.key)),
        year: num(w.year),
        venue: strOrNull(w.venue),
        url: strOrNull(w.url),
        verified: bool(w.verified),
        differences: isObj(w.differences)
          ? Object.fromEntries(Object.entries(w.differences).filter(([, d]) => typeof d === 'string'))
          : {},
      })),
    claimed_delta: strOrNull(raw.claimed_delta),
    method: strOrNull(raw.method),
    validation: {
      kind,
      mve_plan: strOrNull(validation.mve_plan),
      success_threshold: strOrNull(validation.success_threshold),
      kill_criteria: strOrNull(validation.kill_criteria),
      upgrade_experiment: strOrNull(validation.upgrade_experiment),
    },
    resources: normalizeResources(raw.resources),
    risks: strings(raw.risks),
    scores: normalizeScores(raw.scores),
    rigor: normalizeRigor(raw.rigor),
    rubric_version: strOrNull(raw.rubric_version),
    venue_fit: arr(raw.venue_fit)
      .filter(isObj)
      .map((f) => ({
        target_id: str(f.target_id),
        level: str(f.level, 'below') as VenueLevel,
        gaps: strings(f.gaps),
        confidence: (f.confidence === 'high' || f.confidence === 'medium' ? f.confidence : 'low') as VenueFit['confidence'],
        disagreement: num(f.disagreement),
        rationale: strOrNull(f.rationale),
        scope_match: num(f.scope_match),
        judges: strings(f.judges),
        profile_version: strOrNull(f.profile_version),
        profile_layer: strOrNull(f.profile_layer) as VenueFit['profile_layer'],
        profile_name: strOrNull(f.profile_name),
        unconfirmed_fields: strings(f.unconfirmed_fields),
        assessed_at: strOrNull(f.assessed_at),
        rubric_version: strOrNull(f.rubric_version),
        stale_fields: strings(f.stale_fields),
        low_confidence_only: bool(f.low_confidence_only),
        notes: normalizeNotes(f.notes),
        record: normalizeRecord(f.record),
      })),
    outdated_verdicts: strings(raw.outdated_verdicts),
    outdated_reasons: (isObj(raw.outdated_reasons) ? raw.outdated_reasons : {}) as Record<string, string>,
    primary_venue: strOrNull(raw.primary_venue),
    status: str(raw.status, 'candidate') as PointStatus,
    stage: strOrNull(raw.stage) as PointStage | null,
    flags: normalizeFlags(raw),
    evidence_type: strOrNull(raw.evidence_type) as EvidenceType | null,
    reasoning_reviews: normalizeReasoningReviews(raw.reasoning_reviews),
    reasoning_check: normalizeReasoningCheck(raw.reasoning_check),
    conclusion: normalizeConclusion(raw.conclusion),
    cost_usd: num(raw.cost_usd) ?? 0,
    pinned: bool(raw.pinned),
    history: normalizeHistory(raw.history),
    created_at: strOrNull(raw.created_at),
    updated_at: strOrNull(raw.updated_at),
    revision: num(raw.revision) ?? 0,
    literature_checked_at: strOrNull(raw.literature_checked_at),
    negative_memory: bool(raw.negative_memory),
    archive_reason: strOrNull(raw.archive_reason),
    archived_from: strOrNull(raw.archived_from) as PointStatus | null,
    composite: num(raw.composite) ?? num(raw.primary_score),
    composites: composites(raw.composites),
    primary_target: strOrNull(raw.primary_target) ?? strOrNull(raw.primary_venue),
    legacy_scores: bool(raw.legacy_scores) || bool(raw.rubric_outdated),
    user_inputs: normalizeUserInputs(raw.user_inputs),
    draft: normalizeDraft(raw.draft),
    draft_job: raw.draft_job === undefined ? undefined : strOrNull(raw.draft_job),
    // only the `select` answer carries it (whether the fine assessment starts, plan D11a)
    ...(isObj(raw.fine_assessment)
      ? {
          fine_assessment: {
            target: strOrNull(raw.fine_assessment.target),
            planned: bool(raw.fine_assessment.planned),
            reason: strOrNull(raw.fine_assessment.reason),
          },
        }
      : {}),
    assumptions: normalizeAssumptions(raw.assumptions),
    open_fixes: raw.open_fixes === null ? null : num(raw.open_fixes),
    earlier_review_rule: raw.earlier_review_rule === undefined ? undefined : bool(raw.earlier_review_rule),
    revisions: normalizeRevisions(raw.revisions),
    can_revise: bool(raw.can_revise),
    archived_by_user: bool(raw.archived_by_user),
    archive_reason_typed: bool(raw.archive_reason_typed),
    note_withheld: bool(raw.note_withheld),
    note_source: strOrNull(raw.note_source) as ResearchPoint['note_source'],
    ratings: arr(raw.ratings).filter(isObj) as unknown as PointRating[],
    card_digest: str(raw.card_digest),
    revision_pending: bool(raw.revision_pending),
    check_outdated: bool(raw.check_outdated),
    experiment_evidence: normalizeEvidence(raw.experiment_evidence),
  };
}

function normalizeRevisions(input: unknown): PointRevision[] {
  return arr(input)
    .filter(isObj)
    .map((rv) => ({
      previous: isObj(rv.previous) ? { ...rv.previous } : {},
      check: normalizeReasoningCheck(rv.check),
      reviews: normalizeReasoningReviews(rv.reviews),
      changes: arr(rv.changes)
        .filter(isObj)
        .map((c) => ({
          objection: str(c.objection),
          response: str(c.response),
        }))
        .filter((c) => c.objection !== '' || c.response !== ''),
      model: str(rv.model),
      ts: str(rv.ts),
      seq: num(rv.seq),
    }));
}

/** The recorded experiment evidence; lists and arms are made safe, `null` when there is none. */
function normalizeEvidence(input: unknown): ExperimentEvidence | null {
  if (!isObj(input) || typeof input.metric !== 'string') return null;
  const arm = (v: unknown) => {
    const a: Raw = isObj(v) ? v : {};
    return { seeds: arr(a.seeds).filter((x): x is number => typeof x === 'number'), n: num(a.n) ?? 0, mean: num(a.mean), std: num(a.std) };
  };
  return {
    ...(input as unknown as ExperimentEvidence),
    runs: arr(input.runs).filter(isObj) as unknown as ExperimentEvidence['runs'],
    method: arm(input.method),
    baseline: arm(input.baseline),
    notes: strings(input.notes),
    rigor: (isObj(input.rigor) ? input.rigor : {}) as ExperimentEvidence['rigor'],
    void_runs: strings(input.void_runs),
    p_value: num(input.p_value),
    e_score: num(input.e_score) ?? 0,
  };
}

function normalizeWork(w: Raw): ClosestWork {
  return {
    key: str(w.key),
    title: str(w.title, str(w.key)),
    year: num(w.year),
    venue: strOrNull(w.venue),
    url: strOrNull(w.url),
    verified: bool(w.verified),
    differences: isObj(w.differences)
      ? Object.fromEntries(Object.entries(w.differences).filter(([, d]) => typeof d === 'string'))
      : {},
  } as ClosestWork;
}

const REFERENCE_KINDS = ['doi', 'arxiv', 'openalex', 'dblp', 'pmid', 'openreview', 'title', 'pdf'] as const;
const REFERENCE_STATUSES: ReferenceStatus[] = [
  'resolved',
  'retracted',
  'read',
  'not_found',
  'unverifiable',
  'invalid',
  'error',
  'unreadable',
];

function normalizeReference(r: Raw): ReferenceResolution {
  const kind = REFERENCE_KINDS.find((k) => k === r.kind) ?? 'title';
  const status = REFERENCE_STATUSES.find((k) => k === r.status) ?? 'error';
  return {
    input: str(r.input),
    kind,
    status,
    work: isObj(r.work) ? normalizeWork(r.work) : null,
    pdf_path: strOrNull(r.pdf_path),
    pdf_title: strOrNull(r.pdf_title),
    pages: num(r.pages),
    hidden_text_removed: bool(r.hidden_text_removed),
    issues: strings(r.issues),
  };
}

/** Core `UserInputs` (null for agent points and points stored before it existed). */
export function normalizeUserInputs(raw: unknown): UserInputs | null {
  if (!isObj(raw)) return null;
  const source = isObj(raw.source) ? raw.source : null;
  return {
    idea: str(raw.idea),
    title: strOrNull(raw.title),
    hypothesis: strOrNull(raw.hypothesis),
    method: strOrNull(raw.method),
    dataset: strOrNull(raw.dataset),
    datasets: strings(raw.datasets),
    papers: strings(raw.papers),
    pdfs: arr(raw.pdfs)
      .filter(isObj)
      .map((f) => ({ name: str(f.name), path: str(f.path), sha256: str(f.sha256), size: num(f.size) ?? 0 })),
    references: arr(raw.references).filter(isObj).map(normalizeReference),
    venue: strOrNull(raw.venue),
    source: source
      ? { name: str(source.name), sha256: str(source.sha256), job_id: strOrNull(source.job_id), index: num(source.index) ?? 0 }
      : null,
  };
}

function normalizeDraft(raw: unknown): DraftInfo | null {
  if (!isObj(raw)) return null;
  return { job_id: strOrNull(raw.job_id), completed: bool(raw.completed), error: strOrNull(raw.error) };
}

const BASIS_KINDS = ['paper', 'prior_answer', 'config', 'user_note'] as const;

/** Recorded assumptions of a point (GET /points/{pid}); entries without text or basis are dropped. */
function normalizeAssumptions(raw: unknown): PointAssumption[] {
  return arr(raw)
    .filter(isObj)
    .flatMap((a): PointAssumption[] => {
      const basis: Raw = isObj(a.basis) ? a.basis : {};
      const kind = BASIS_KINDS.find((k) => k === basis.kind);
      const text = str(a.text);
      const ref = str(basis.ref);
      if (!text || !kind || !ref) return [];
      return [
        {
          id: str(a.id),
          text,
          category: str(a.category, 'other'),
          basis: { kind, ref, quote: strOrNull(basis.quote) },
          point_id: strOrNull(a.point_id),
          job_id: strOrNull(a.job_id),
          created_at: strOrNull(a.created_at),
          recorded_by: str(a.recorded_by, 'user'),
        },
      ];
    });
}

function normalizeNotes(raw: unknown): VerdictNote[] {
  return arr(raw)
    .filter(isObj)
    .filter((n) => typeof n.code === 'string' && n.code !== '')
    .map((n) => ({
      code: str(n.code),
      severity: (n.severity === 'blocking' || n.severity === 'warning' ? n.severity : 'info') as VerdictNote['severity'],
      message: str(n.message),
      params: isObj(n.params) ? (n.params as VerdictNote['params']) : {},
    }));
}

/** The judgment record of a verdict (older verdicts have none: `null`); lists always present. */
function normalizeRecord(raw: unknown): JudgmentRecord | null {
  if (!isObj(raw)) return null;
  return {
    ...(raw as unknown as JudgmentRecord),
    judges: arr(raw.judges).filter(isObj) as unknown as JudgmentRecord['judges'],
    caps: strings(raw.caps),
    prompt_refs: strings(raw.prompt_refs),
    ranks: arr(raw.ranks).filter(isObj) as unknown as JudgmentRecord['ranks'],
    systems: strings(raw.systems),
    scope: isObj(raw.scope) ? (raw.scope as unknown as JudgmentRecord['scope']) : null,
  };
}

/**
 * A question option without a leading enumeration (`1. `, `2) `, `(3) `, `4、`). Options never
 * carry numbering (clients number them); this is a defensive strip for older servers/agents.
 * Requires a space after `.`, `)` and `:` so that `1.5x faster` or `3D meshes` stay intact.
 */
export function stripOptionNumber(option: string): string {
  const stripped = option.replace(/^\s*(?:\(\d{1,3}\)\s*|\d{1,3}[.)．:：]\s+|\d{1,3}、\s*)/, '');
  return stripped.trim() === '' ? option.trim() : stripped.trim();
}

// -- runs, curves, ledger and paper values (lists may be missing on older servers) ----------------

/** `GET …/runs/{rid}`: keep the summary fields, ensure `ledger` is a list. */
export function normalizeRunDetail(input: unknown): RunDetail {
  const raw: Raw = isObj(input) ? input : {};
  return { ...(raw as unknown as RunDetail), ledger: arr(raw.ledger) as RunDetail['ledger'] };
}

function normalizeCurveSeries(s: Raw): CurveSeries {
  return {
    name: str(s.name),
    split: strOrNull(s.split),
    seed: num(s.seed),
    unit: strOrNull(s.unit),
    x: s.x === 'step' ? 'step' : 'index',
    points: arr(s.points)
      .filter((p): p is [number, number] => Array.isArray(p) && p.length >= 2 && num(p[0]) !== null && num(p[1]) !== null)
      .map((p) => [p[0], p[1]]),
    count: num(s.count) ?? 0,
    downsampled: bool(s.downsampled),
  };
}

/** `GET …/runs/{rid}/curves`: ensure the metric and series lists are present. */
export function normalizeRunCurves(input: unknown): RunCurves {
  const raw: Raw = isObj(input) ? input : {};
  const source = isObj(raw.source) ? { file: str(raw.source.file), sha256: str(raw.source.sha256) } : null;
  return {
    run: str(raw.run),
    source,
    metrics: strings(raw.metrics),
    series: arr(raw.series).filter(isObj).map(normalizeCurveSeries),
    truncated: bool(raw.truncated),
    skipped: num(raw.skipped) ?? 0,
    lines: num(raw.lines) ?? 0,
  };
}

/** `GET …/ledger`: ensure the items list and total are present. */
export function normalizeLedgerResponse(input: unknown): LedgerResponse {
  const raw: Raw = isObj(input) ? input : {};
  return { items: arr(raw.items) as LedgerItem[], total: num(raw.total) ?? arr(raw.items).length };
}

function normalizePaperValue(v: Raw): PaperValue {
  const source = isObj(v.source) ? v.source : {};
  return {
    key: str(v.key),
    value: num(v.value) ?? 0,
    number: str(v.number),
    unit: str(v.unit),
    text: str(v.text),
    run: str(v.run),
    experiment: str(v.experiment),
    point: strOrNull(v.point),
    entry: str(v.entry),
    name: str(v.name),
    split: strOrNull(v.split),
    seed: num(v.seed),
    step: num(v.step),
    ledger_unit: strOrNull(v.ledger_unit),
    source: { file: str(source.file), line: num(source.line) },
  };
}

/** `GET …/papers/{pid}/values`: ensure the lists are present; `keys_used`/`unknown_keys` stay null on error. */
export function normalizePaperValuesView(input: unknown): PaperValuesView {
  const raw: Raw = isObj(input) ? input : {};
  const keysError = isObj(raw.keys_error)
    ? { code: str(raw.keys_error.code), message: strOrNull(raw.keys_error.message) ?? undefined, details: isObj(raw.keys_error.details) ? raw.keys_error.details : undefined }
    : null;
  return {
    paper: str(raw.paper),
    file: str(raw.file),
    values: arr(raw.values).filter(isObj).map(normalizePaperValue),
    runs: strings(raw.runs),
    excluded: arr(raw.excluded).filter(isObj).map((e) => ({ run: str(e.run), reason: str(e.reason) })),
    unused_formats: strings(raw.unused_formats),
    keys_used: Array.isArray(raw.keys_used) ? strings(raw.keys_used) : null,
    unknown_keys: Array.isArray(raw.unknown_keys) ? strings(raw.unknown_keys) : null,
    ...(keysError ? { keys_error: keysError } : {}),
  };
}
