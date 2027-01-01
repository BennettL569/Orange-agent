import { Link } from 'react-router';
import type {
  CardConclusion,
  ConclusionValue,
  Confidence,
  EvidenceType,
  ExperimentEvidence,
  JobState,
  PaperStatus,
  PointFlags,
  PointOrigin,
  PointStage,
  PointStatus,
  ReasoningCheck,
  VenueLevel,
  WorkspaceId,
} from '@orange/sdk';
import { useT } from '../i18n/useT';
import { reviewNote } from '../lib/points';
import { Badge, TONE_CLASSES, type Tone } from './ui';
import { useVenueName } from './venueNames';

export const STATUS_TONE: Record<PointStatus, Tone> = {
  draft: 'accent',
  candidate: 'neutral',
  unverified: 'neutral',
  queued: 'info',
  verifying: 'progress',
  verified: 'success',
  inconclusive: 'warning',
  below_bar: 'warning',
  rejected: 'danger',
  selected: 'violet',
  in_progress: 'accent',
  completed: 'teal',
  archived: 'neutral',
};

export function StatusBadge({ status, checked = false, revised = false }: { status: PointStatus; checked?: boolean; revised?: boolean }) {
  const { t, label } = useT();
  if (revised && status === 'verified') return <Badge tone="warning">{t('web.points.status_recheck')}</Badge>;
  return <Badge tone={STATUS_TONE[status]}>{status === 'verified' && checked ? t('web.points.status_checked') : label(`points.status.${status}`)}</Badge>;
}

/** Work stage of a point in progress (plan §5.2: planning → … → reviewing); nothing without one. */
export function StageBadge({ stage }: { stage: PointStage | null | undefined }) {
  const { t, label } = useT();
  if (!stage) return null;
  return (
    <Badge tone="accent" title={t('web.points.stage_badge_title')}>
      {label(`points.stage.${stage}`)}
    </Badge>
  );
}

export function OriginBadge({ origin }: { origin: PointOrigin }) {
  const { label } = useT();
  return <Badge tone={origin === 'user' ? 'accent' : 'neutral'}>{label(`points.origin.${origin}`)}</Badge>;
}

const VERIFIED_STATUSES: readonly PointStatus[] = ['verified', 'selected', 'in_progress', 'completed'];

type EvidencePoint = {
  status: PointStatus;
  evidence_type: EvidenceType | null;
  experiment_evidence?: ExperimentEvidence | null;
  reasoning_check?: ReasoningCheck | null;
  open_fixes?: number | null;
  check_outdated?: boolean | null;
};

/** A point checked by reasoning whose text was changed since, by a revision or by the user: the old result says nothing about the new text. */
export function changedUnchecked(p: EvidencePoint): boolean {
  return VERIFIED_STATUSES.includes(p.status) && p.evidence_type === 'reasoning' && Boolean(p.check_outdated);
}

/** Whether a paper may treat the point as verified (same rule as `build_writing_pack`, orange_core/papers/pack.py). */
export function packVerified(p: EvidencePoint): boolean {
  return VERIFIED_STATUSES.includes(p.status) && !changedUnchecked(p);
}

/** "Verified (reasoning)" vs "Verified (experiment)" (plan §5.3). */
export function EvidenceBadge({ point }: { point: EvidencePoint }) {
  const { label } = useT();
  if (!point.evidence_type || !VERIFIED_STATUSES.includes(point.status)) return null;
  if (changedUnchecked(point)) return <Badge tone="warning">{label('points.status_label.verified_revision_unchecked')}</Badge>;
  const reasoning = point.evidence_type === 'reasoning';
  const checked = reasoning && (point.reasoning_check != null || point.open_fixes != null);
  const openFixes =
    point.open_fixes ?? point.reasoning_check?.defects.filter((d) => d.state === 'todo' && !d.done).length ?? 0;
  return (
    <Badge tone={reasoning ? 'info' : 'success'}>
      <span aria-hidden="true">{reasoning ? '∴' : '⚗'}</span>
      {checked
        ? label('points.status_label.verified_reasoning_checked', { n: openFixes })
        : label(`points.status_label.verified_${point.evidence_type}`)}
    </Badge>
  );
}

/** Checked points use the open-item count; older reasoning points keep their original evidence label. */
export function EvidenceNote({ point }: { point: EvidencePoint }) {
  const { t } = useT();
  if (!point.evidence_type || !VERIFIED_STATUSES.includes(point.status)) return null;
  // a plan that could not tell leaves the whole checklist to the user
  const fromPlan = Object.values(point.experiment_evidence?.plan?.answers ?? {}).some((a) => a?.source === 'plan');
  let key: string | null = `web.point.evidence_hint.experiment${fromPlan ? '_plan' : ''}`;
  if (changedUnchecked(point)) key = reviewNote(point);
  else if (point.evidence_type !== 'experiment') {
    const checked = point.reasoning_check != null || point.open_fixes != null;
    key = `web.point.evidence_hint.reasoning${checked ? '_checked' : ''}${point.experiment_evidence ? '_with_experiment' : ''}`;
  }
  return (
    <p className="muted text-xs" data-testid="evidence-note">
      {key && t(key)}
    </p>
  );
}

/** Judges disagree by more than 1 point on some dimension (plan §5.3). */
export function NeedsReviewBadge() {
  const { t } = useT();
  return (
    <Badge tone="warning">
      <span aria-hidden="true">⚠</span>
      {t('web.point.needs_review_short')}
    </Badge>
  );
}

/** Scored under an older rubric: not ranked with current scores (plan §5.3). */
export function LegacyBadge() {
  const { t } = useT();
  return <Badge tone="neutral">{t('web.points.legacy')}</Badge>;
}

const FLAG_TONE: Record<'needs_input' | 'paused' | 'failed' | 'stale', Tone> = {
  needs_input: 'warning',
  paused: 'neutral',
  failed: 'danger',
  stale: 'warning',
};

type FlagKey = keyof typeof FLAG_TONE;

export function FlagBadges({ flags, ws, pointId }: { flags: Partial<PointFlags> | null | undefined; ws?: string; pointId?: string }) {
  const { label } = useT();
  const active = (Object.keys(FLAG_TONE) as FlagKey[]).filter((f) => flags?.[f] === true);
  if (active.length === 0) return null;
  return (
    <>
      {active.map((flag) =>
        flag === 'needs_input' && ws ? (
          <Link
            key={flag}
            to={`/w/${encodeURIComponent(ws)}/inbox${pointId ? `?point=${encodeURIComponent(pointId)}` : ''}`}
            className={`badge no-underline hover:underline ${TONE_CLASSES[FLAG_TONE[flag]]}`}
          >
            {label(`points.flag.${flag}`)}
          </Link>
        ) : (
          <Badge key={flag} tone={FLAG_TONE[flag]}>
            {label(`points.flag.${flag}`)}
          </Badge>
        ),
      )}
    </>
  );
}

export const CONCLUSION_TONE: Record<ConclusionValue, Tone> = {
  recommend: 'success',
  doable_with_gaps: 'warning',
  not_recommended: 'danger',
  not_assessed: 'neutral',
};

export function ConclusionBadge({ value }: { value: ConclusionValue }) {
  const { label } = useT();
  return <Badge tone={CONCLUSION_TONE[value]}>{label(`points.conclusion.${value}`)}</Badge>;
}

/**
 * Conclusion line on top of a card (plan §5.3.1): verdict + one-sentence reason + next step.
 * `reason_key` / `next_step_key` are message keys formatted with `args`; target ids in `args`
 * are shown with their venue names.
 */
export function ConclusionLine({ conclusion, ws }: { conclusion: CardConclusion | null; ws: WorkspaceId }) {
  const { t, tryT } = useT();
  const venueName = useVenueName(ws);
  if (!conclusion) {
    return <p className="muted text-sm italic">{t('web.point.no_conclusion')}</p>;
  }
  const args: Record<string, string | number> = { ...conclusion.args };
  if (typeof args.target === 'string') args.target = venueName(args.target);
  const reason = conclusion.reason_key ? tryT(conclusion.reason_key, args) : null;
  const next = conclusion.next_step_key ? tryT(conclusion.next_step_key, args) : null;
  return (
    <div className={`rounded-md border px-4 py-3 ${TONE_CLASSES[CONCLUSION_TONE[conclusion.value]]}`} data-testid="conclusion">
      <p className="flex flex-wrap items-baseline gap-2">
        <strong className="font-serif text-base">
          <ConclusionText value={conclusion.value} />
        </strong>
        {reason && <span>{reason}</span>}
      </p>
      {next && (
        <p className="mt-1 text-sm">
          <span className="font-medium">{t('web.point.next_step')}</span> {next}
        </p>
      )}
      {conclusion.note && <p className="mt-1 text-sm italic">{conclusion.note}</p>}
    </div>
  );
}

function ConclusionText({ value }: { value: ConclusionValue }) {
  const { label } = useT();
  return <>{label(`points.conclusion.${value}`)}</>;
}

export const LEVEL_TONE: Record<VenueLevel, Tone> = {
  meets: 'success',
  borderline: 'warning',
  below: 'danger',
  out_of_scope: 'neutral',
};

export function LevelBadge({ level }: { level: VenueLevel }) {
  const { label } = useT();
  return <Badge tone={LEVEL_TONE[level]}>{label(`venues.level.${level}`)}</Badge>;
}

export function ConfidenceText({ confidence }: { confidence: Confidence }) {
  const { label } = useT();
  return <>{label(`venues.confidence.${confidence}`)}</>;
}

export const JOB_STATE_TONE: Record<JobState, Tone> = {
  pending: 'neutral',
  running: 'progress',
  waiting_input: 'warning',
  paused: 'neutral',
  completed: 'success',
  failed: 'danger',
  cancelled: 'neutral',
  orphaned: 'warning',
};

export function JobStateBadge({ state }: { state: JobState }) {
  const { label } = useT();
  return <Badge tone={JOB_STATE_TONE[state]}>{label([`jobs.state.${state}`, `web.jobs.state.${state}`])}</Badge>;
}

export const PAPER_STATUS_TONE: Record<PaperStatus, Tone> = {
  draft: 'neutral',
  outline_pending: 'warning',
  outline_confirmed: 'info',
  drafting: 'progress',
  built: 'teal',
  reviewing: 'violet',
  revising: 'progress',
  submittable: 'success',
  cancelled: 'neutral',
  archived: 'neutral',
};

/** Paper status (`web.paper.status.<status>`: short labels; `papers.status.*` is the CLI's longer text). */
export function PaperStatusBadge({ status }: { status: PaperStatus }) {
  const { label } = useT();
  return <Badge tone={PAPER_STATUS_TONE[status] ?? 'neutral'}>{label([`web.paper.status.${status}`, `papers.status.${status}`])}</Badge>;
}
