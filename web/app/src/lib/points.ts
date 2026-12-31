import {
  POINT_STATUSES,
  RIGOR_ITEMS,
  type EvidenceType,
  type PointAction,
  type PointFlags,
  type PointOrigin,
  type PointRow,
  type PointStage,
  type PointStatus,
  type Rigor,
  type VenueLevel,
} from '@orange/sdk';

/** Kanban columns in pipeline order; `archived` is only shown when requested. */
export const BOARD_COLUMNS: readonly PointStatus[] = POINT_STATUSES;

/**
 * Statuses with a "verify" action: enqueue / request_verify / retry, plus `queued` (the point waits:
 * verify starts a verification job when no exploration will pick it up).
 */
const VERIFIABLE: readonly PointStatus[] = ['candidate', 'unverified', 'inconclusive', 'queued'];
/** Recheck when stale, awaiting a pending revision, checked under the earlier rule, or when the check judged another text. */
const RECHECKABLE: readonly PointStatus[] = ['verified', 'below_bar', 'rejected'];

const canVerify = (p: ActionInput): boolean =>
  VERIFIABLE.includes(p.status) ||
  (RECHECKABLE.includes(p.status) &&
    (Boolean(p.flags?.stale) || Boolean(p.revision_pending) || Boolean(p.earlier_review_rule) || checkOutdated(p)));
const PAUSABLE: readonly PointStatus[] = ['queued', 'verifying', 'in_progress'];

type ActionInput = {
  status: PointStatus;
  pinned: boolean;
  flags?: Partial<PointFlags> | null;
  revision_pending?: boolean | null;
  earlier_review_rule?: boolean | null;
  check_outdated?: boolean | null;
  evidence_type?: EvidenceType | null;
};

/** The reasoning check judged another text and decides the point (no recorded experiment does). */
const checkOutdated = (p: ActionInput): boolean => Boolean(p.check_outdated) && p.evidence_type !== 'experiment';
/** Same rule as core `revision_unchecked` (orange_core/points/model.py). */
const revisionUnchecked = (p: ActionInput): boolean => Boolean(p.revision_pending) && checkOutdated(p);

/** Concluded statuses from which a point can be verified again. */
export const REVERIFIABLE: readonly PointStatus[] = ['verified', 'below_bar', 'rejected', 'inconclusive'];

/** Which text a stored reasoning check belongs to: same rule as core `review_note` (orange_core/points/model.py). */
export function reviewNote(p: Pick<ActionInput, 'status' | 'check_outdated' | 'evidence_type'>): string | null {
  if (p.check_outdated) {
    const again = REVERIFIABLE.includes(p.status) && p.evidence_type !== 'experiment';
    return again ? 'points.review.outdated_verify' : 'points.review.outdated';
  }
  return p.status === 'queued' || p.status === 'verifying' ? 'points.review.waiting' : null;
}

/**
 * Why `verify` / `select` cannot run right now although the status allows them (core guards
 * `needs_input` and `paused`, plan §5.2), or `null`. The value is a `points.transition_error.*` reason.
 */
export function blockedReason(p: ActionInput): 'needs_input' | 'paused' | null {
  if (!canVerify(p) && p.status !== 'verified') return null;
  if (p.flags?.needs_input) return 'needs_input';
  if (p.flags?.paused) return 'paused';
  return null;
}

/** Actions offered in the UI for a point (the server still validates every transition). */
export function allowedActions(p: ActionInput): PointAction[] {
  const out: PointAction[] = [];
  const blocked = blockedReason(p) !== null;
  if (canVerify(p) && !blocked) out.push('verify');
  // a card revised after its last check is verified again first
  if (p.status === 'verified' && !blocked && !revisionUnchecked(p)) out.push('select');
  // the work stages after `selected` (plan §5.2): start → change stage → complete
  if (p.status === 'selected') out.push('start_work');
  if (p.status === 'in_progress') out.push('advance_stage', 'complete');
  if (PAUSABLE.includes(p.status) && !p.flags?.paused) out.push('pause');
  if (p.flags?.paused && p.status !== 'archived') out.push('resume');
  if (p.status !== 'archived') out.push(p.pinned ? 'unpin' : 'pin');
  out.push(p.status === 'archived' ? 'restore' : 'archive');
  if (p.status === 'archived') out.push('purge');
  return out;
}

/** Points that failed a check: once archived they are not suggested again anyway (core `PointService.archive`). */
export function failedCheck(status: PointStatus | null | undefined): boolean {
  return status === 'rejected' || status === 'below_bar';
}

/** Work stages in order (core `Stage`); going back to an earlier one needs a reason. */
export const WORK_STAGES = ['planning', 'experimenting', 'analyzing', 'writing', 'reviewing'] as const satisfies readonly PointStage[];

/** Moving from `current` to `next` goes back (the server then requires a reason). */
export function isBackwardStage(current: PointStage | null | undefined, next: PointStage): boolean {
  if (!current) return false;
  return WORK_STAGES.indexOf(next as (typeof WORK_STAGES)[number]) < WORK_STAGES.indexOf(current as (typeof WORK_STAGES)[number]);
}

/** Points a batch verification can take (the server skips the others and says why). */
export function batchVerifiable(p: ActionInput): boolean {
  return canVerify(p) && blockedReason(p) === null;
}

/** Card drafts the user can confirm (`draft` → `unverified`; open draft questions are cancelled). */
export function confirmableDraft(p: { status: PointStatus }): boolean {
  return p.status === 'draft';
}

export type DraftState = 'pending' | 'waiting' | 'ready' | 'error' | 'not_started';

/**
 * Where a card draft stands: drafting (`pending`), waiting for an answer, `ready` to review, failed
 * (`error`, worded by `points.draft.error.<code>`), or no draft job ran (e.g. none could start).
 */
export function draftState(
  p: { flags?: Partial<PointFlags> | null; draft?: { job_id: string | null; completed: boolean; error: string | null } | null },
  jobActive: boolean,
): DraftState {
  if (p.draft?.error) return 'error';
  if (p.flags?.needs_input) return 'waiting';
  if (p.draft?.completed) return 'ready';
  return jobActive ? 'pending' : 'not_started';
}

/** Points whose scores use an older rubric and that a re-score would judge again (plan §5.20). */
export function needsRescore(p: { status: PointStatus; legacy_scores?: boolean }): boolean {
  return Boolean(p.legacy_scores) && p.status !== 'archived' && p.status !== 'verifying';
}

const LEVEL_RANK: Record<VenueLevel, number> = { meets: 3, borderline: 2, below: 1, out_of_scope: 0 };

export function levelRank(level: VenueLevel): number {
  return LEVEL_RANK[level] ?? 0;
}

export function rigorSummary(rigor: Partial<Rigor> | null | undefined): { passed: number; known: number; total: number } {
  const total = RIGOR_ITEMS.length;
  if (!rigor) return { passed: 0, known: 0, total };
  let passed = 0;
  let known = 0;
  for (const item of RIGOR_ITEMS) {
    const v = rigor[item];
    if (v !== null && v !== undefined) known += 1;
    if (v === true) passed += 1;
  }
  return { passed, known, total };
}

export type SortKey = 'composite' | 'updated' | 'id' | 'cost' | 'title';

export interface PointFilter {
  q: string;
  origin: PointOrigin | 'all';
  status: PointStatus | 'all';
  needsInput: boolean;
  showArchived: boolean;
}

export const DEFAULT_FILTER: PointFilter = { q: '', origin: 'all', status: 'all', needsInput: false, showArchived: false };

export function filterPoints<T extends PointRow>(points: readonly T[], f: PointFilter): T[] {
  const q = f.q.trim().toLowerCase();
  return points.filter((p) => {
    if (!f.showArchived && p.status === 'archived') return false;
    if (f.origin !== 'all' && p.origin !== f.origin) return false;
    if (f.status !== 'all' && p.status !== f.status) return false;
    if (f.needsInput && !p.flags.needs_input) return false;
    if (q && !`${p.id} ${p.title} ${p.slug}`.toLowerCase().includes(q)) return false;
    return true;
  });
}

/**
 * Ranking (plan §5.3.1 "hard gates + weighted score + pinned", §5.3 legacy scores are not ranked
 * with current ones): pinned first; for the composite sort, current-rubric points before legacy
 * ones and points passing the hard gates before the others; then by key.
 */
export function sortPoints<T extends PointRow>(points: readonly T[], key: SortKey): T[] {
  const cmp: Record<SortKey, (a: T, b: T) => number> = {
    composite: (a, b) =>
      Number(a.legacy_scores) - Number(b.legacy_scores) ||
      Number(a.passes_gates === false) - Number(b.passes_gates === false) ||
      (b.composite ?? -1) - (a.composite ?? -1),
    updated: (a, b) => (b.updated_at ?? '').localeCompare(a.updated_at ?? ''),
    id: (a, b) => a.id.localeCompare(b.id),
    cost: (a, b) => b.cost_usd - a.cost_usd,
    title: (a, b) => a.title.localeCompare(b.title),
  };
  return [...points].sort((a, b) => Number(b.pinned) - Number(a.pinned) || cmp[key](a, b) || a.id.localeCompare(b.id));
}
