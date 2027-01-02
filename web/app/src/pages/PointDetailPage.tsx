import { useId, useState, type FormEvent } from 'react';
import { Link, useNavigate, useParams } from 'react-router';
import {
  DIFFERENCE_AXES,
  RIGOR_ITEMS,
  SCORE_DIMENSIONS,
  type DimensionScore,
  type EventActor,
  type PackResult,
  type ResearchPoint,
  type ScoreDimension,
  type VenueFit,
  type WorkspaceId,
  isApiError,
} from '@orange/sdk';
import { useExportPack, useJudgement, usePapers, usePoint, usePointAction, useReviewScore, useRuns, useVenues, useVenueProfile, useWithholdNotes, type ArchiveChoice } from '../api/hooks';
import { usePlan } from '../api/planHooks';
import { useReadOnly } from '../api/useReadOnly';
import {
  ConclusionLine,
  ConfidenceText,
  EvidenceBadge,
  EvidenceNote,
  FlagBadges,
  LegacyBadge,
  LevelBadge,
  NeedsReviewBadge,
  OriginBadge,
  StatusBadge,
  changedUnchecked,
  packVerified,
} from '../components/domain';
import { PaperStatusBadge } from '../components/domain';
import { ArchiveReasonDialog } from '../components/ArchiveDialog';
import { AssessVenuesDialog } from '../components/AssessVenuesDialog';
import { evidenceExplanation, EvidenceSection } from '../components/EvidenceSection';
import { NewPaperDialog } from '../components/NewPaperDialog';
import { PointActions } from '../components/PointActions';
import { PlanStatus, ReplacedByPlan } from '../components/plan/PlanStatus';
import { PointReview, ReviewDefectList } from '../components/PointReview';
import { CardEditButtons, DraftPanel } from '../components/PointDrafts';
import { RaiseBudgetDialog } from '../components/RaiseBudgetDialog';
import { RatingDialog } from '../components/RatingDialog';
import { RatingLines } from '../components/RatingOverview';
import { RescoreDialog } from '../components/RescoreDialog';
import { useToast } from '../components/Toasts';
import { PackResultView } from '../components/WritingPack';
import { Badge, Dialog, EmptyState, ErrorState, isStaleConflict, Loading, NotCurrentNotice, Section, TONE_CLASSES, useErrorText } from '../components/ui';
import { useVenueName } from '../components/venueNames';
import { useT, type Translator } from '../i18n/useT';
import { fieldLabel } from '../lib/profileLabels';
import { failedCheck, needsRescore, rigorSummary } from '../lib/points';
import { safeHttpUrl, workKeyUrl } from '../lib/safeUrl';
import { showsOrangesView, useMarkScoresSeen } from '../lib/scoresSeen';
import { useMoney } from '../lib/useMoney';
import { usePageTitle } from '../lib/usePageTitle';

/** The composite refers to this target: the point's own primary target, else the configured primary. */
function usePrimaryTarget(ws: WorkspaceId, p: ResearchPoint | undefined): string | null {
  const venues = useVenues(ws);
  if (!p) return null;
  return p.primary_target ?? p.primary_venue ?? venues.data?.targets.find((x) => x.priority === 'primary')?.id ?? null;
}

export function PointDetailPage() {
  const { ws = '', pid = '' } = useParams();
  const { t, label } = useT();
  const point = usePoint(ws, pid);
  const navigate = useNavigate();
  const base = `/w/${encodeURIComponent(ws)}`;
  usePageTitle(point.data ? `${point.data.id} ${point.data.title}` : pid, ws);
  const primaryTarget = usePrimaryTarget(ws, point.data);
  const { readOnly, hint } = useReadOnly(ws);
  const [raiseBudget, setRaiseBudget] = useState(false);
  useMarkScoresSeen(ws, point.data && showsOrangesView(point.data.composite, point.data.conclusion?.value) ? [point.data.id] : []);

  if (point.isPending) return <Loading />;
  // a later request that failed takes the page away only when the point is gone: an open editor keeps its text
  if (!point.data || (isApiError(point.error) && point.error.status === 404)) return <ErrorState error={point.error} onRetry={() => void point.refetch()} />;
  const p = point.data;

  return (
    <article aria-labelledby="point-title" className="grid grid-cols-1 gap-5">
      <nav aria-label={t('web.common.breadcrumb')} className="text-sm">
        <Link to={`${base}/points`}>← {t('web.nav.points')}</Link>
      </nav>
      {point.isError && <NotCurrentNotice error={point.error} onRetry={() => void point.refetch()} />}

      <header className="grid grid-cols-1 gap-3">
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="muted font-mono">{p.id}</span>
          <StatusBadge status={p.status} checked={p.evidence_type === 'reasoning' && (p.reasoning_check != null || p.open_fixes != null)} revised={changedUnchecked(p)} />
          <EvidenceBadge point={p} />
          {p.stage && <Badge tone="accent">{label(`points.stage.${p.stage}`)}</Badge>}
          <OriginBadge origin={p.origin} />
          <FlagBadges flags={p.flags} ws={ws} pointId={p.id} />
          {p.pinned && (
            <Badge>
              <span aria-hidden="true">📌</span> {t('web.points.pinned')}
            </Badge>
          )}
          {Object.values(p.scores).some((s) => s?.needs_human_review) && <NeedsReviewBadge />}
        </div>
        <h1 id="point-title" className="text-2xl leading-tight sm:text-3xl">
          {p.title}
        </h1>
        <EvidenceNote point={p} />
        <ConclusionLine conclusion={p.conclusion} ws={ws} />
        {p.flags.needs_input && p.status !== 'draft' && (
          <p className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`}>
            {t('web.point.needs_input')}{' '}
            <Link to={`${base}/inbox?point=${encodeURIComponent(p.id)}`}>{t('web.point.go_inbox')}</Link>
          </p>
        )}
        {p.flags.paused && p.flags.paused_reason === 'budget' && (
          <div className={`flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="paused-budget">
            <span>{t('web.point.paused_budget', { id: p.id })}</span>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => setRaiseBudget(true)} disabled={readOnly} title={readOnly ? hint : undefined}>
              {t('web.point.add_budget_continue')}
            </button>
          </div>
        )}
        {p.status === 'archived' && <ArchivedNote ws={ws} point={p} />}
        <PointActions ws={ws} point={p} size="md" onPurged={() => void navigate(`${base}/points`)} />
        <CardEditButtons ws={ws} point={p} />
      </header>

      <div className="grid grid-cols-1 gap-5 lg:grid-cols-5">
        <div className="grid min-w-0 grid-cols-1 content-start gap-5 lg:col-span-3">
          {p.status === 'draft' && <DraftPanel ws={ws} point={p} />}
          <Overview ws={ws} point={p} />
          {p.status !== 'draft' && <MyRating ws={ws} point={p} />}
          <Scores ws={ws} point={p} primaryTarget={primaryTarget} />
          <PointReview ws={ws} point={p} />
          <EvidenceSection ws={ws} point={p} />
          <VenueMatrix ws={ws} point={p} primaryTarget={primaryTarget} />
          <ClosestWork point={p} />
        </div>
        <div className="grid min-w-0 grid-cols-1 content-start gap-5 lg:col-span-2">
          <ValidationPlan ws={ws} point={p} />
          <Assumptions point={p} />
          <Revisions point={p} />
          <Runs ws={ws} pointId={p.id} />
          <PointPapers ws={ws} point={p} />
          <WritingPack ws={ws} point={p} />
          <History point={p} />
        </div>
      </div>
      <RaiseBudgetDialog ws={ws} open={raiseBudget} onClose={() => setRaiseBudget(false)} pointId={p.id} />
    </article>
  );
}

/** The reason for archiving and the one of the rating say different things: the page says which one counts. */
const hasTwoReasons = (p: ResearchPoint): boolean => {
  const rated = p.ratings?.at(-1)?.reason;
  return Boolean(p.archive_reason_typed && p.archive_reason && rated && p.archive_reason.trim() !== rated);
};

/** Why the point is archived and whether the idea may come back; both can be changed without a restore. */
function ArchivedNote({ ws, point: p }: { ws: WorkspaceId; point: ResearchPoint }) {
  const tr = useT();
  const { t } = tr;
  const toast = useToast();
  const errorText = useErrorText();
  const archive = usePointAction(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const [editing, setEditing] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const typed = p.archive_reason_typed ? (p.archive_reason ?? '') : '';
  const reason = typed || (p.archive_reason ? historyReason(p.archive_reason, tr) : '');
  // of this reason and the one of the rating the explorers are told the newer one
  const rating = p.ratings?.at(-1);
  const rated = p.note_source === 'rating' ? [rating?.reason, rating?.known_work].filter(Boolean).join(' — ') : '';
  const two = hasTwoReasons(p);
  const judgement = useJudgement(ws, rated !== '' || two).data;
  const passedOn = judgement?.enabled && judgement.passed_on.lines.some((line) => line.ids.includes(p.id));
  const kept = Boolean(p.negative_memory) || failedCheck(p.archived_from);
  const blocked = kept && Boolean(p.archived_by_user);
  const change = (choice: ArchiveChoice, done: string) => {
    if (readOnly) return;
    setFailure(null);
    archive.mutate(
      { point: p, action: 'archive', extra: choice },
      {
        onSuccess: () => {
          setEditing(false);
          toast.push({ kind: 'success', message: t(done, { id: p.id }) });
        },
        onError: (err) => setFailure(isStaleConflict(err) ? t(editing ? 'web.points.archive.edit_conflict' : 'web.points.conflict') : errorText(err)),
      },
    );
  };
  const button = { type: 'button', className: 'btn btn-sm', disabled: archive.isPending || readOnly, title: readOnly ? hint : undefined } as const;
  return (
    <div className="grid gap-1 rounded-md border border-stone-200 px-3 py-2 text-sm dark:border-stone-700" data-testid="archived-note">
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 break-words">{reason ? t('web.points.archive.reason_line', { reason }) : t('web.points.archive.no_reason')}</span>
        <button {...button} aria-label={t('web.points.archive.edit_aria', { id: p.id })} onClick={() => setEditing(true)}>
          {t('web.points.archive.edit')}
        </button>
        {!blocked && (
          <button {...button} onClick={() => change({ negative_memory: true }, 'web.points.archive.blocked')}>
            {t('web.points.archive.block')}
          </button>
        )}
      </div>
      {p.note_source === 'archive' && p.note_withheld && <HeldBack ws={ws} pid={p.id} />}
      {p.note_source === 'archive' && two && passedOn && <p>{t('web.points.archive.passed_on')}</p>}
      {p.note_source === 'rating' && two && <p>{t('web.reasons.only_newest')}</p>}
      {rated && passedOn && <p className="[overflow-wrap:anywhere]">{t('web.points.archive.rating_passed_on', { text: rated })}</p>}
      {kept && <p className="muted text-xs">{t(blocked ? 'web.points.archive.blocked' : 'web.points.archive.same_words', { id: p.id })}</p>}
      {failure && !editing && (
        <p role="alert" className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
          {failure}
        </p>
      )}
      {editing && (
        <ArchiveReasonDialog
          ws={ws}
          pointId={p.id}
          initial={typed}
          busy={archive.isPending}
          failure={failure}
          onClose={() => {
            setEditing(false);
            setFailure(null);
          }}
          onSave={(text) => change({ reason: text }, text ? 'web.points.archive.saved' : 'web.points.archive.removed')}
        />
      )}
    </div>
  );
}

/** The user does not want the explorers to be told what they wrote about the point. */
function HeldBack({ ws, pid }: { ws: WorkspaceId; pid: string }) {
  const { t } = useT();
  const errorText = useErrorText();
  const withhold = useWithholdNotes(ws);
  const { readOnly, hint } = useReadOnly(ws);
  return (
    <div className="flex flex-wrap items-center gap-2">
      <span>{t('web.points.archive.not_passed_on')}</span>
      <button
        type="button"
        className="btn btn-sm"
        disabled={withhold.isPending || readOnly}
        title={readOnly ? hint : undefined}
        aria-label={t('web.reasons.undo_aria', { ids: pid })}
        onClick={() => withhold.mutate({ ids: [pid], withheld: false })}
      >
        {t('web.reasons.undo')}
      </button>
      {withhold.isError && (
        <p role="alert" className={`w-full rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
          {errorText(withhold.error)}
        </p>
      )}
    </div>
  );
}

/** What the user thinks of the point; given here, next to the scores, it is never blind. */
function MyRating({ ws, point: p }: { ws: WorkspaceId; point: ResearchPoint }) {
  const { t } = useT();
  const { readOnly, hint } = useReadOnly(ws);
  const [open, setOpen] = useState(false);
  const ratings = [...(p.ratings ?? [])].reverse();
  const [current, ...earlier] = ratings;
  return (
    <Section
      title={t('web.rate.mine_one')}
      actions={
        // one button before and after the first answer: the focus comes back to it when the dialog closes
        <button
          type="button"
          className="btn btn-sm"
          disabled={readOnly}
          title={readOnly ? hint : undefined}
          aria-label={current && t('web.rate.change_aria', { id: p.id })}
          onClick={() => setOpen(true)}
        >
          {t(current ? 'web.rate.change' : 'web.rate.rate_point')}
        </button>
      }
    >
      <div className="grid gap-3 text-sm" data-testid="my-rating">
        {current ? (
          <>
            <RatingLines rating={current} changed={current.idea.digest !== p.card_digest} />
            {/* it stands at the sentence it is about, the newest one: else with the archive reason */}
            {p.note_source === 'rating' && p.note_withheld && <HeldBack ws={ws} pid={p.id} />}
            {p.note_source === 'archive' && hasTwoReasons(p) && <p>{t(current.known_work ? 'web.reasons.only_newest_work' : 'web.reasons.only_newest')}</p>}
            {p.status === 'candidate' && current.answer !== 'unsure' && (
              <p>{t(current.answer === 'worth' ? 'points.rating.not_retired' : 'points.rating.not_verified_alone')}</p>
            )}
            {earlier.length > 0 && (
              <details>
                <summary className="muted cursor-pointer">{t('web.rate.earlier', { count: earlier.length })}</summary>
                <ul className="mt-3 grid gap-3">
                  {earlier.map((rating) => (
                    <li key={rating.seq} className="border-t border-stone-200/70 pt-3 dark:border-stone-800">
                      <RatingLines rating={rating} />
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </>
        ) : (
          <p>{t('points.rating.question')}</p>
        )}
      </div>
      {open && <RatingDialog ws={ws} pid={p.id} here onClose={() => setOpen(false)} />}
    </Section>
  );
}

function Overview({ ws, point: p }: { ws: WorkspaceId; point: ResearchPoint }) {
  const { t, label, formatMoney, formatDate } = useT();
  const money = useMoney(ws);
  const rows: [string, string | null | undefined][] = [
    ['problem', p.problem],
    ['hypothesis', p.hypothesis],
    ['motivation', p.motivation],
    ['claimed_delta', p.claimed_delta],
    ['method', p.method],
  ];
  const r = p.resources;
  const hasResources = r.datasets.length > 0 || Boolean(r.compute) || r.est_cost_cny !== null;
  return (
    <Section title={t('web.point.section.card')}>
      <dl className="grid gap-3 text-sm">
        {rows
          .filter(([, v]) => v)
          .map(([k, v]) => (
            <div key={k}>
              <dt className="label">{t(`web.point.field.${k}`)}</dt>
              <dd className="leading-relaxed whitespace-pre-line">{v}</dd>
            </div>
          ))}
        {hasResources && (
          <div>
            <dt className="label">{t('web.point.field.resources')}</dt>
            <dd>
              <dl className="grid grid-cols-[auto_1fr] gap-x-3 gap-y-1" data-testid="resources">
                {r.datasets.length > 0 && (
                  <>
                    <dt className="muted">{label('points.view.label.datasets')}</dt>
                    <dd>{r.datasets.join(', ')}</dd>
                  </>
                )}
                {r.compute && (
                  <>
                    <dt className="muted">{label('points.view.label.compute')}</dt>
                    <dd>{r.compute}</dd>
                  </>
                )}
                {r.est_cost_cny !== null && (
                  <>
                    <dt className="muted">{label('points.view.label.est_cost')}</dt>
                    <dd>{formatMoney(r.est_cost_cny, 'CNY')}</dd>
                  </>
                )}
              </dl>
            </dd>
          </div>
        )}
        {p.risks.length > 0 && (
          <div>
            <dt className="label">{t('web.point.field.risks')}</dt>
            <dd>
              <ul className="list-disc pl-5">
                {p.risks.map((r) => (
                  <li key={r}>{r}</li>
                ))}
              </ul>
            </dd>
          </div>
        )}
        <div className="muted flex flex-wrap gap-x-4 gap-y-1 text-xs">
          <span>{t('web.point.cost', { cost: money.cost(p.cost_usd) })}</span>
          {p.updated_at && <span>{t('web.point.updated', { time: formatDate(p.updated_at) })}</span>}
          <span>{t('web.point.revision', { revision: p.revision })}</span>
        </div>
      </dl>
    </Section>
  );
}

/** Seven dimensions as 0–5 bars with ± disagreement and expandable evidence (plan §5.3.1). */
function Scores({ ws, point: p, primaryTarget }: { ws: WorkspaceId; point: ResearchPoint; primaryTarget: string | null }) {
  const { t, label, formatScore } = useT();
  const venueName = useVenueName(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const rigor = rigorSummary(p.rigor);
  const [rescoring, setRescoring] = useState(false);
  const [reviewing, setReviewing] = useState<ScoreDimension | null>(null);
  return (
    <Section
      title={t('web.point.section.scores')}
      actions={
        <span className="muted text-sm" data-testid="composite">
          {primaryTarget ? t('web.point.composite_for', { target: venueName(primaryTarget) }) : t('web.point.composite')}:{' '}
          <strong className="font-serif text-lg text-ink tabular-nums dark:text-stone-100" title={p.composite != null ? String(p.composite) : undefined}>
            {formatScore(p.composite)}
          </strong>
          {p.rubric_version && (
            // `rubric-1` → "rubric 1" (the message already says "rubric")
            <span className="ml-2 text-xs">{t('web.point.rubric', { version: p.rubric_version.replace(/^rubric[-_ ]?/i, '') })}</span>
          )}
          {p.legacy_scores && (
            <span className="ml-2">
              <LegacyBadge />
            </span>
          )}
        </span>
      }
    >
      {p.legacy_scores && (
        <div className={`mb-3 flex flex-wrap items-center gap-2 rounded border px-3 py-1.5 text-xs ${TONE_CLASSES.warning}`}>
          <span>{t('web.point.rubric_outdated')}</span>
          {needsRescore(p) && (
            <button type="button" className="btn btn-sm" onClick={() => setRescoring(true)} data-testid="rescore-point">
              {t('web.points.rescore.button')}
            </button>
          )}
        </div>
      )}
      {rescoring && <RescoreDialog ws={ws} ids={[p.id]} onClose={() => setRescoring(false)} />}
      {reviewing && <ScoreReviewDialog ws={ws} point={p} dim={reviewing} onClose={() => setReviewing(null)} />}
      <p className="muted mb-2 text-xs" id={`legend-${p.id}`} data-testid="scores-legend">
        {t('web.point.scores_legend')}
      </p>
      <ul className="grid gap-1" aria-label={t('web.point.section.scores')} aria-describedby={`legend-${p.id}`}>
        {SCORE_DIMENSIONS.map((d) => {
          const validEvidence =
            p.experiment_evidence &&
            p.experiment_evidence.valid !== false &&
            !p.experiment_evidence.card_changed &&
            (p.experiment_evidence.void_runs?.length ?? 0) === 0
              ? p.experiment_evidence
              : null;
          return (
            <li key={d}>
              <DimensionRow dim={d} score={p.scores[d]} explanation={d === 'E' && validEvidence ? evidenceExplanation({ label }, validEvidence) : undefined} onReview={p.legacy_scores ? undefined : () => setReviewing(d)} reviewDisabled={readOnly} reviewTitle={readOnly ? hint : undefined} />
            </li>
          );
        })}
        <li>
          <RigorRow point={p} passed={rigor.passed} known={rigor.known} total={rigor.total} />
        </li>
      </ul>
    </Section>
  );
}

function ScoreBar({ value, disagreement, label }: { value: number | null; disagreement?: number | null; label: string }) {
  const pct = value === null ? 0 : (Math.max(0, Math.min(5, value)) / 5) * 100;
  const lo = value === null || !disagreement ? null : (Math.max(0, value - disagreement) / 5) * 100;
  const hi = value === null || !disagreement ? null : (Math.min(5, value + disagreement) / 5) * 100;
  return (
    <div
      className="relative h-2.5 w-full rounded-full bg-stone-200 dark:bg-stone-800"
      role="meter"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={5}
      aria-valuenow={value ?? undefined}
    >
      <div className="h-full rounded-full bg-accent-500" style={{ width: `${pct}%` }} />
      {lo !== null && hi !== null && (
        <div
          className="absolute top-1/2 h-4 -translate-y-1/2 rounded-sm border-x-2 border-stone-700 dark:border-stone-300"
          style={{ left: `${lo}%`, width: `${Math.max(1, hi - lo)}%` }}
          aria-hidden="true"
        />
      )}
      {[1, 2, 3, 4].map((tick) => (
        <span key={tick} className="absolute top-0 h-full w-px bg-white/70 dark:bg-stone-950/70" style={{ left: `${tick * 20}%` }} aria-hidden="true" />
      ))}
    </div>
  );
}

/**
 * Score row layout: on phones the bar gets its own full-width line under "letter · name · value"
 * (a 4-column row would leave the bar a few pixels wide); from `sm` up everything is one line.
 */
const ROW_GRID =
  'grid cursor-pointer grid-cols-[0.75rem_1.5rem_minmax(0,1fr)_auto] items-center gap-x-2 gap-y-1.5 text-sm marker:content-none sm:grid-cols-[0.75rem_2rem_minmax(6rem,9rem)_minmax(0,1fr)_6.5rem] [&::-webkit-details-marker]:hidden';
const ROW_BAR = 'order-last col-span-4 sm:order-none sm:col-span-1';

function Chevron() {
  return (
    <span aria-hidden="true" className="muted inline-block text-xs transition-transform group-open:rotate-90">
      ▶
    </span>
  );
}

function DimensionRow({ dim, score, explanation, onReview, reviewDisabled, reviewTitle }: { dim: ScoreDimension; score: DimensionScore | undefined; explanation?: string; onReview?: () => void; reviewDisabled?: boolean; reviewTitle?: string }) {
  const { t, label, formatNumber, formatDate } = useT();
  const review = score?.human_review ?? null;
  const name = label(`points.dimension.${dim}`);
  const value = score?.value ?? null;
  const evidence = score?.evidence ?? [];
  const judges = score?.judges ?? [];
  const spread = score?.disagreement ? formatNumber(score.disagreement, { maximumFractionDigits: 1 }) : null;
  const shown = value === null ? '—' : formatNumber(value, { maximumFractionDigits: 1 });
  const aria = spread ? t('web.point.score_aria_spread', { dim: name, value: shown, spread }) : t('web.point.score_aria', { dim: name, value: shown });
  return (
    <details className="group rounded-md px-1 py-1.5 open:bg-stone-50 dark:open:bg-stone-800/40" data-testid={`dim-${dim}`}>
      <summary className={ROW_GRID} title={t('web.point.expand_hint')}>
        <Chevron />
        <span className="font-mono font-semibold">{dim}</span>
        <span className="truncate">{name}</span>
        <span className={ROW_BAR}>
          <ScoreBar value={value} disagreement={score?.disagreement} label={aria} />
        </span>
        <span className="text-right whitespace-nowrap tabular-nums">
          {value === null ? (
            <span className="muted">{t('web.point.not_scored')}</span>
          ) : (
            <>
              <strong>{shown}</strong>
              {spread ? <span className="muted"> ±{spread}</span> : null}
            </>
          )}
          {score?.needs_human_review && (
            <span className="ml-1 text-amber-700 dark:text-amber-300" data-testid={`review-${dim}`}>
              <span aria-hidden="true">⚠</span>
              <span className="sr-only">{t('web.point.needs_review')}</span>
            </span>
          )}
          {review && (
            <span className="ml-1 text-emerald-700 dark:text-emerald-300" data-testid={`reviewed-${dim}`}>
              <span aria-hidden="true">✓</span>
              <span className="sr-only">{t('web.point.reviewed_by_you')}</span>
            </span>
          )}
        </span>
      </summary>
      <div className="mt-2 ml-6 grid gap-2 text-sm sm:ml-14">
        {score?.needs_human_review && (
          <div className="flex flex-wrap items-center gap-2">
            <Badge tone="warning">{t('web.point.needs_review')}</Badge>
            {onReview && (
              <button type="button" className="btn btn-sm" onClick={onReview} disabled={reviewDisabled} title={reviewTitle} data-testid={`review-open-${dim}`}>
                {t('web.point.review.button')}
              </button>
            )}
          </div>
        )}
        {review && (
          <p className="text-xs" data-testid={`review-line-${dim}`}>
            {t('web.point.review.line', {
              previous: formatNumber(review.previous_value, { maximumFractionDigits: 2 }),
              value: formatNumber(review.value, { maximumFractionDigits: 2 }),
              date: formatDate(review.ts),
            })}{' '}
            <span className="muted">{review.note}</span>
          </p>
        )}
        {explanation && <p data-testid="evidence-explanation">{explanation}</p>}
        {evidence.length === 0 ? (
          <p className="muted text-xs">{t('web.point.no_evidence')}</p>
        ) : (
          <div>
            <p className="label">{t('web.point.evidence')}</p>
            <ul className="list-disc pl-5">
              {evidence.map((e) => (
                <li key={e}>{e}</li>
              ))}
            </ul>
          </div>
        )}
        {judges.length > 0 && (
          <div>
            <p className="label">{t('web.point.judges')}</p>
            <ul className="grid gap-1">
              {judges.map((j) => (
                <li key={`${j.model}-${j.value}`} className="text-xs">
                  <span className="font-mono">{j.model}</span> <span className="muted">({j.family})</span> — <strong>{j.value}</strong>
                  {j.rationale && <span className="muted">: {j.rationale}</span>}
                </li>
              ))}
            </ul>
          </div>
        )}
      </div>
    </details>
  );
}

function RigorRow({ point, passed, known, total }: { point: ResearchPoint; passed: number; known: number; total: number }) {
  const { t, label, formatDate } = useT();
  const name = label('points.view.heading.rigor');
  const aria = known === 0 ? t('web.point.rigor_aria_unknown', { total }) : t('web.point.rigor_aria', { passed, total });
  return (
    <details className="group rounded-md px-1 py-1.5 open:bg-stone-50 dark:open:bg-stone-800/40" data-testid="dim-R">
      <summary className={ROW_GRID} title={t('web.point.expand_hint')}>
        <Chevron />
        <span className="font-mono font-semibold">R</span>
        <span className="truncate">{name}</span>
        <span className={ROW_BAR}>
          <ScoreBar value={known === 0 ? null : passed} label={aria} />
        </span>
        <span className="text-right whitespace-nowrap tabular-nums">
          {known === 0 ? <span className="muted">{t('web.point.not_scored')}</span> : t('web.point.rigor_value', { passed, total })}
        </span>
      </summary>
      <ul className="mt-2 ml-6 grid gap-1 text-sm sm:ml-14">
        {RIGOR_ITEMS.map((item) => {
          const v = point.rigor[item];
          return (
            <li key={item} className="flex items-center gap-2">
              <span aria-hidden="true" className={v === true ? 'text-emerald-700 dark:text-emerald-400' : v === false ? 'text-red-700 dark:text-red-400' : 'muted'}>
                {v === true ? '✓' : v === false ? '✗' : '○'}
              </span>
              <span>{label(`points.rigor.${item}`)}</span>
              <span className="sr-only">{t(v === true ? 'web.point.rigor_pass' : v === false ? 'web.point.rigor_fail' : 'web.point.rigor_unknown')}</span>
            </li>
          );
        })}
      </ul>
      {point.experiment_evidence?.recorded_at && (
        <p className="muted mt-2 ml-6 text-xs sm:ml-14">{label('points.evidence.statement', { date: formatDate(point.experiment_evidence.recorded_at) })}</p>
      )}
    </details>
  );
}

const EXPERIMENT_GAPS: ReadonlySet<string> = new Set(['evidence_missing', 'experiment_required', 'experiment_pending']);

/** The verdict stops at “borderline” for want of experiment evidence. */
const stopsWithoutExperiment = (f: VenueFit) => f.level === 'borderline' && (f.record?.threshold_gaps ?? []).some((g) => EXPERIMENT_GAPS.has(g.code));

const PRIORITY_ORDER = { primary: 0, secondary: 1, fallback: 2 } as const;

/** Venue-fit matrix: one row per target, in priority order (plan §5.3.1, §5.4). */
/**
 * One row per configured target (with its 0–100 composite under that target's own weights, plan
 * §5.3.1) and per assessed target; a target not assessed yet shows its score only.
 */
/** Statuses a venue assessment accepts (`explore/assess_job.py` ASSESSABLE_STATUSES). */
const ASSESSABLE: ReadonlySet<string> = new Set(['verified', 'below_bar', 'inconclusive', 'selected', 'in_progress', 'completed']);

function VenueMatrix({ ws, point, primaryTarget }: { ws: WorkspaceId; point: ResearchPoint; primaryTarget: string | null }) {
  const { t, label, tryT, formatNumber, formatScore } = useT();
  const venueName = useVenueName(ws);
  const venues = useVenues(ws);
  const targets = venues.data?.targets ?? [];
  const priorityOf = (id: string) => (id === primaryTarget ? 'primary' : (targets.find((x) => x.id === id)?.priority ?? null));
  const fits = new Map(point.venue_fit.map((f) => [f.target_id, f]));
  const outdated = new Set(point.outdated_verdicts ?? []);
  const outdatedHint = (id: string) =>
    point.outdated_reasons?.[id] === 'profile_changed' ? t('web.venues.outdated_profile') : t('web.point.venue.outdated_hint');
  const outdatedHints = [...new Set(point.venue_fit.filter((f) => outdated.has(f.target_id)).map((f) => outdatedHint(f.target_id)))];
  const composites = point.composites ?? {};
  const profileOf = (id: string) => venues.data?.profiles.find((p) => p.id === id);
  const profileChanged = (id: string) => outdated.has(id) && point.outdated_reasons?.[id] === 'profile_changed';
  const ids = [...new Set([...Object.keys(composites), ...fits.keys()])].sort((a, b) => {
    const pa = priorityOf(a);
    const pb = priorityOf(b);
    return (pa ? PRIORITY_ORDER[pa] : 3) - (pb ? PRIORITY_ORDER[pb] : 3);
  });
  // the built-in sentence about tier profiles would be wrong for the user's own ones
  const anyOwn = ids.some((id) => profileOf(id)?.editable || (fits.get(id)?.profile_layer ?? 'builtin') !== 'builtin');
  const anySpread = point.venue_fit.some((f) => typeof f.disagreement === 'number' && f.disagreement > 0);
  const showTable = ids.length > 0 && (point.venue_fit.length > 0 || Object.values(composites).some((v) => v !== null));
  // a verdict made before the flag existed (no judgment record) takes its target's flag (§5.4 item 5)
  const lowOnlyOf = (f: VenueFit) =>
    !!f.low_confidence_only || (!f.record && !!targets.find((x) => x.id === f.target_id)?.low_confidence_only);
  const anyLowOnly = point.venue_fit.some(lowOnlyOf);
  // the verdict's expired fields; else the target profile's current ones (§5.21)
  const staleOf = (f: VenueFit) =>
    f.stale_fields && f.stale_fields.length > 0 ? f.stale_fields : (targets.find((x) => x.id === f.target_id)?.stale_fields ?? []);
  const [assessing, setAssessing] = useState(false);
  const canAssess = ASSESSABLE.has(point.status) && !point.legacy_scores && Object.keys(point.scores).length > 0;
  return (
    <Section
      title={t('web.point.section.venues')}
      actions={
        canAssess ? (
          <button type="button" className="btn btn-sm" onClick={() => setAssessing(true)} data-testid="assess-venues">
            {t('web.points.assess.button')}
          </button>
        ) : undefined
      }
    >
      {assessing && <AssessVenuesDialog ws={ws} ids={[point.id]} onClose={() => setAssessing(false)} />}
      {point.venue_fit.length === 0 && <EmptyState>{t('web.point.no_venue_fit')}</EmptyState>}
      {showTable && (
        <div className="orange-scrollbar overflow-x-auto">
          <table className="data-table data-table-compact sm:min-w-[600px] max-sm:block" data-testid="venue-fit-table">
            <thead className="max-sm:sr-only">
              <tr>
                <th scope="col" className="sm:min-w-48">{t('web.point.venue.target')}</th>
                <th scope="col" className="whitespace-nowrap">{t('web.point.venue.priority')}</th>
                <th scope="col" className="text-right whitespace-nowrap">
                  {t('web.point.venue.composite')}
                </th>
                <th scope="col" className="whitespace-nowrap">{t('web.point.venue.level')}</th>
                <th scope="col" className="whitespace-nowrap">{t('web.point.venue.gaps')}</th>
                <th scope="col" className="whitespace-nowrap">{t('web.point.venue.confidence')}</th>
              </tr>
            </thead>
            <tbody className="max-sm:block">
              {ids.map((id) => {
                const f = fits.get(id);
                const priority = priorityOf(id);
                const spread =
                  f && typeof f.disagreement === 'number' && f.disagreement > 0 ? formatNumber(f.disagreement, { maximumFractionDigits: 1 }) : null;
                const stale = f ? staleOf(f) : [];
                // notes already said by the stale line are not repeated
                const notes = (f?.notes ?? []).filter(
                  (n) => !(stale.length > 0 && (n.code === 'profile_stale' || n.code === 'ai_policy_stale')),
                );
                const hasDetails = !!f && (f.gaps.length > 0 || !!f.rationale || notes.length > 0 || !!f.record);
                const isOutdated = !!f && outdated.has(id);
                return (
                  <tr
                    key={id}
                    data-testid={`venue-${id}`}
                    className="max-sm:grid max-sm:grid-cols-[minmax(0,1fr)_auto] max-sm:gap-x-3 max-sm:gap-y-1.5 max-sm:border-b max-sm:border-stone-200 max-sm:py-3 max-sm:last:border-b-0 max-sm:dark:border-stone-800"
                  >
                    <th scope="row" className="font-medium break-words sm:min-w-48 max-sm:col-span-2 max-sm:border-0 max-sm:p-0">
                      <VenueTitle ws={ws} id={id} name={profileOf(id) ? venueName(id) : (f?.profile_name ?? id)} known={!!profileOf(id)} />
                      {f?.profile_layer && f.profile_layer !== 'builtin' && (
                        <span className="muted block text-xs font-normal" data-testid="venue-profile">
                          {t('web.venues.verdict_profile', { layer: label(`web.venues.layer.${f.profile_layer}`), version: f.profile_version ?? '' })}
                          {/* only after a change: the stored name is in the language of the assessment */}
                          {f.profile_name && profileChanged(id) && profileOf(id) && f.profile_name !== venueName(id) && (
                            <JudgedAs ws={ws} id={id} name={f.profile_name} />
                          )}
                        </span>
                      )}
                      {(f?.unconfirmed_fields?.length ?? 0) > 0 && (
                        <span className="block text-xs font-normal text-amber-800 dark:text-amber-300" data-testid="venue-unconfirmed">
                          {t('web.venues.verdict_unconfirmed', { fields: f!.unconfirmed_fields!.map((k) => fieldLabel(tryT, k)).join(', ') })}
                        </span>
                      )}
                      {spread && <span className="muted block text-xs font-normal">{t('web.point.venue.spread', { spread })}</span>}
                      {stale.length > 0 && (
                        <span className="block text-xs font-normal text-amber-800 dark:text-amber-300" data-testid="venue-stale">
                          <span aria-hidden="true">⚠ </span>
                          {label('venues.stale.fields', { fields: stale.join(', ') })}
                        </span>
                      )}
                    </th>
                    <td className="max-sm:order-2 max-sm:self-center max-sm:border-0 max-sm:p-0">
                      {priority ? (
                        <Badge tone={priority === 'primary' ? 'accent' : 'neutral'}>{label(`venues.priority.${priority}`)}</Badge>
                      ) : (
                        <span className="muted">—</span>
                      )}
                    </td>
                    <td
                      className="text-right font-serif tabular-nums max-sm:order-3 max-sm:self-center max-sm:border-0 max-sm:p-0"
                      data-testid={`composite-${id}`}
                    >
                      <span className="muted mr-1 font-sans text-xs sm:hidden" aria-hidden="true">
                        {t('web.point.venue.composite')}
                      </span>
                      {formatScore(composites[id] ?? null)}
                    </td>
                    {f ? (
                      <>
                        <td className="max-sm:order-4 max-sm:border-0 max-sm:p-0">
                          <div className="flex flex-wrap items-center gap-1">
                            <LevelBadge level={f.level} />
                            {isOutdated && (
                              <span data-testid="venue-outdated">
                                <Badge tone="warning" title={outdatedHint(id)} className="w-max max-w-28 rounded-md px-1.5 py-0.5 text-left leading-4 whitespace-normal">
                                  {profileChanged(id) ? t('web.venues.outdated_profile_badge') : t('web.point.venue.outdated')}
                                </Badge>
                                <span className="sr-only"> — {outdatedHint(id)}</span>
                              </span>
                            )}
                          </div>
                          {stopsWithoutExperiment(f) && (
                            <p className="muted mt-1 max-w-56 text-xs" data-testid="evidence-hint">
                              {label('venues.gap.evidence_hint')}
                            </p>
                          )}
                        </td>
                        <td className="max-sm:col-span-2 max-sm:order-6 max-sm:border-0 max-sm:p-0">
                          {!hasDetails ? (
                            <span className="muted">0</span>
                          ) : (
                            <details>
                              <summary className="cursor-pointer whitespace-nowrap">{t('web.point.venue.gap_count', { count: f.gaps.length })}</summary>
                              {f.gaps.length > 0 && (
                                <ul className="mt-1 list-disc pl-5 text-xs">
                                  {f.gaps.map((g) => (
                                    <li key={g}>{g}</li>
                                  ))}
                                </ul>
                              )}
                              {f.rationale && (
                                <p className="mt-1 text-xs">
                                  <span className="font-medium">{label('points.view.label.rationale')}:</span> {f.rationale}
                                </p>
                              )}
                              {notes.length > 0 && (
                                <div className="mt-1 text-xs" data-testid="venue-notes">
                                  <span className="font-medium">{label('venues.record.notes')}:</span>
                                  <ul className="list-disc pl-5">
                                    {notes.map((n, i) => (
                                      <li key={`${n.code}-${i}`}>{tryT(`venues.feasibility.${n.code}`, n.params ?? {}) ?? n.message}</li>
                                    ))}
                                  </ul>
                                </div>
                              )}
                              {f.record && <JudgmentRecordView record={f.record} />}
                            </details>
                          )}
                        </td>
                        <td className="whitespace-nowrap max-sm:order-5 max-sm:self-start max-sm:border-0 max-sm:p-0 max-sm:text-right">
                          <span className="muted mr-1 text-xs sm:hidden" aria-hidden="true">
                            {t('web.point.venue.confidence')}
                          </span>
                          <ConfidenceText confidence={f.confidence} />
                          {lowOnlyOf(f) && (
                            <span data-testid="venue-low-estimate">
                              <span aria-hidden="true"> ≈</span>
                              <span className="sr-only">{label('venues.confidence.low_estimate')}</span>
                            </span>
                          )}
                        </td>
                      </>
                    ) : (
                      <td colSpan={3} className="muted text-xs max-sm:col-span-2 max-sm:order-4 max-sm:border-0 max-sm:p-0">
                        {t('web.point.venue.not_assessed')}
                      </td>
                    )}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
      {anySpread && <p className="muted mt-2 text-xs">{t('web.point.venue.spread_legend')}</p>}
      {outdatedHints.map((hint) => (
        <p key={hint} className="muted mt-2 text-xs" aria-hidden="true">
          {hint}
        </p>
      ))}
      {anyLowOnly && (
        <p className="muted mt-2 text-xs" aria-hidden="true">
          ≈ {label('venues.confidence.low_estimate')}
        </p>
      )}
      <p className="muted mt-2 text-xs">
        {anyOwn ? t('web.venues.disclaimer_own') : label('venues.disclaimer.tier')} {label('venues.no_probability')}
      </p>
    </Section>
  );
}

/** The name a verdict was made under, when the profile no longer has it in either language. */
function JudgedAs({ ws, id, name }: { ws: WorkspaceId; id: string; name: string }) {
  const { t } = useT();
  const profile = useVenueProfile(ws, id);
  if (!profile.data) return null;
  const current = (profile.data.profile as { name?: unknown }).name;
  const names = typeof current === 'string' ? [current] : Object.values(current ?? {});
  return names.includes(name) ? null : <span className="block">{t('web.venues.judged_as', { name })}</span>;
}

/** A target's name, linked to its profile while one exists. */
function VenueTitle({ ws, id, name, known }: { ws: WorkspaceId; id: string; name: string; known: boolean }) {
  return known && /^(venue|tier)\//.test(id) ? (
    <Link className="hover:underline" to={`/w/${ws}/venues/${id}`}>
      {name}
    </Link>
  ) : (
    <>{name}</>
  );
}

/** How a venue verdict was reached (§5.4 item 3): scope check, simulated reviewers, caps, ranks seen. */
function JudgmentRecordView({ record }: { record: NonNullable<VenueFit['record']> }) {
  const { label, tryT, formatNumber } = useT();
  // a custom system (a university list) has no catalogue name: show its id as imported
  const systemName = (id: string) => tryT(`venues.system.${id}`) ?? id;
  const sep = ', ';
  const lines: { key: string; text: string }[] = [];
  if (record.scope) {
    const verdict = label(`venues.record.scope_verdict.${record.scope.verdict}`);
    lines.push({ key: 'scope', text: label('venues.record.scope', { fit: record.scope.fit, verdict }) });
    if (typeof record.scope.similarity === 'number') {
      const value = formatNumber(record.scope.similarity, { maximumFractionDigits: 2 });
      const { similarity_works: works, similarity_model: model, similarity_window: window } = record.scope;
      const [start, end] = window && window !== 'exemplars' ? window.split('..') : [];
      let text = label('venues.record.similarity', { value });
      // the basis (how many papers, which years, which embedding model) when the verdict recorded it
      if (works && model && window === 'exemplars') text = label('venues.record.similarity_exemplars', { works, model, value });
      else if (works && model && start && end) text = label('venues.record.similarity_basis', { works, start, end, model, value });
      lines.push({ key: 'similarity', text });
    }
  }
  if (record.review_skipped) lines.push({ key: 'skipped', text: label('venues.record.skipped') });
  if (record.caps.length > 0)
    lines.push({ key: 'caps', text: `${label('venues.record.caps')}: ${record.caps.map((c) => label(`venues.cap.${c}`)).join('; ')}` });
  if (typeof record.composite === 'number')
    lines.push({ key: 'composite', text: label('venues.record.composite', { value: formatNumber(record.composite, { maximumFractionDigits: 1 }) }) });
  if (record.ranks.length > 0) {
    const ranks = record.ranks
      .map((r) => {
        const meta = [r.edition, r.origin === 'import' ? label('venues.rank.imported') : null].filter(Boolean);
        return `${systemName(r.system)}: ${r.tier}${meta.length > 0 ? ` (${meta.join(sep)})` : ''}`;
      })
      .join(sep);
    lines.push({ key: 'ranks', text: label('venues.record.ranks', { ranks }) });
  }
  if (record.systems.length > 0)
    lines.push({ key: 'basis', text: label('venues.record.basis', { systems: record.systems.map(systemName).join(sep) }) });
  if (record.prompt_refs.length > 0) lines.push({ key: 'prompts', text: label('venues.record.prompts', { refs: record.prompt_refs.join(sep) }) });
  return (
    <details className="mt-2 text-xs" data-testid="venue-record">
      <summary className="cursor-pointer font-medium">{label('venues.record.title')}</summary>
      <ul className="mt-1 list-disc pl-5">
        {lines.map((l) => (
          <li key={l.key}>{l.text}</li>
        ))}
      </ul>
      {record.judges.length > 0 && (
        <>
          <p className="mt-1 font-medium">{label('venues.record.judges')}</p>
          <ul className="list-disc pl-5">
            {record.judges.map((j, i) => {
              const stance = j.stance + 1;
              if (!j.level)
                return <li key={i}>{label('venues.record.judge_failed', { model: j.model, stance, error: j.error ?? '' })}</li>;
              return (
                <li key={i}>
                  {label('venues.record.judge', { model: j.model, stance, level: label(`venues.level.${j.level}`) })}
                  {j.rationale && <span className="muted block">{j.rationale}</span>}
                  {(['strengths', 'weaknesses', 'missing'] as const).map((k) =>
                    (j[k] ?? []).length > 0 ? (
                      <span key={k} className="block">
                        {label(`venues.record.${k}`)}: {(j[k] ?? []).join('; ')}
                      </span>
                    ) : null,
                  )}
                </li>
              );
            })}
          </ul>
        </>
      )}
    </details>
  );
}

function ClosestWork({ point }: { point: ResearchPoint }) {
  const { t } = useT();
  return (
    <Section title={t('web.point.section.closest')}>
      {point.closest_work.length === 0 ? (
        <EmptyState>{t('web.point.no_closest')}</EmptyState>
      ) : (
        <div className="orange-scrollbar overflow-x-auto">
          <table className="data-table data-table-compact min-w-[540px]">
            <thead>
              <tr>
                <th scope="col" className="min-w-44">{t('web.point.closest.work')}</th>
                {DIFFERENCE_AXES.map((axis) => (
                  <th key={axis} scope="col">
                    {t(`web.point.closest.diff.${axis}`)}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody>
              {point.closest_work.map((w) => {
                const href = safeHttpUrl(w.url) ?? workKeyUrl(w.key);
                return (
                  <tr key={w.key}>
                    <th scope="row" className="max-w-xs font-normal">
                      <div className="font-medium">
                        {href ? (
                          <a href={href} target="_blank" rel="noopener noreferrer">
                            {w.title}
                          </a>
                        ) : (
                          w.title
                        )}
                      </div>
                      <div className="muted mt-0.5 text-xs">
                        {[w.venue, w.year].filter(Boolean).join(' · ')} <span className="font-mono">{w.key}</span>
                      </div>
                      <div className="mt-1">
                        {w.verified ? (
                          <Badge tone="success">✓ {t('web.point.closest.verified')}</Badge>
                        ) : (
                          <Badge tone="warning">{t('web.point.closest.unverified')}</Badge>
                        )}
                      </div>
                    </th>
                    {DIFFERENCE_AXES.map((axis) => (
                      <td key={axis} className="text-xs leading-relaxed">
                        {w.differences[axis] || <span className="muted">—</span>}
                      </td>
                    ))}
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

function ValidationPlan({ ws, point: p }: { ws: WorkspaceId; point: ResearchPoint }) {
  const { t, label } = useT();
  const v = p.validation;
  const plan = usePlan(ws, p.id, p.status !== 'draft').data;
  const replaced = plan?.current ? (['success_threshold', 'kill_criteria'] as const).filter((k) => v[k]) : [];
  const rows: [string, string | null | undefined][] = [
    ['mve_plan', v.mve_plan],
    ['success_threshold', v.success_threshold],
    ['kill_criteria', v.kill_criteria],
    ['upgrade_experiment', v.upgrade_experiment],
  ];
  return (
    <Section title={t('web.point.section.validation')} actions={<Badge tone="info">{label(`points.validation_kind.${v.kind}`)}</Badge>}>
      {p.status !== 'draft' && (
        <div className="mb-3 empty:hidden">
          <PlanStatus ws={ws} point={p} />
        </div>
      )}
      <dl className="grid gap-3 text-sm">
        {rows
          .filter(([k, val]) => val && !(replaced as string[]).includes(k))
          .map(([k, val]) => (
            <div key={k}>
              <dt className="label">{t(`web.point.validation.${k}`)}</dt>
              <dd className="leading-relaxed whitespace-pre-line">{val}</dd>
            </div>
          ))}
        {replaced.length > 0 && (
          <div>
            <dt className="label">{replaced.map((k) => t(`web.point.validation.${k}`)).join(' · ')}</dt>
            <dd>
              <ReplacedByPlan ws={ws} pid={p.id} />
            </dd>
          </div>
        )}
        {rows.every(([, val]) => !val) && !plan?.current && !plan?.draft && <p className="muted">{t('web.point.validation.none')}</p>}
      </dl>
    </Section>
  );
}

/**
 * Non-blocking assumptions Orange recorded for this point instead of asking (plan §5.6): each with the
 * basis it rests on (a paper, an earlier answer, a project setting or a note of yours). The work went
 * on; you can disagree in the inbox or edit the card.
 */
function Assumptions({ point: p }: { point: ResearchPoint }) {
  const { t, label, roleLabel } = useT();
  const items = p.assumptions ?? [];
  if (items.length === 0) return null;
  return (
    <Section title={t('web.point.section.assumptions')}>
      <p className="muted mb-2 text-xs">{t('web.point.assumptions.intro')}</p>
      <ul className="grid gap-3 text-sm" data-testid="point-assumptions">
        {items.map((a) => (
          <li key={a.id}>
            <p className="leading-relaxed">
              <span className="muted mr-1 font-mono text-xs">{a.id}</span>
              {a.text}
            </p>
            <p className="muted mt-0.5 text-xs">
              {t('web.point.assumptions.basis', {
                kind: label(`questions.basis.${a.basis.kind}`),
                ref: a.basis.ref,
                by: a.recorded_by && a.recorded_by !== 'user' ? roleLabel(a.recorded_by) : t('web.point.assumptions.you'),
              })}
            </p>
            {a.basis.quote && <blockquote className="muted mt-1 border-l-2 border-stone-300 pl-2 text-xs italic dark:border-stone-700">{a.basis.quote}</blockquote>}
          </li>
        ))}
      </ul>
    </Section>
  );
}

const REVISION_FIELD_ORDER = [
  'hypothesis',
  'problem',
  'method',
  'title',
  'claimed_delta',
  'validation_idea',
  'datasets',
  'search_queries',
] as const;

/**
 * Audit trail of card revisions made after failed reasoning reviews (collapsed by default).
 */
function Revisions({ point: p }: { point: ResearchPoint }) {
  const { t, label, tryT, formatDate } = useT();
  const items = p.revisions ?? [];
  if (items.length === 0) return null;
  return (
    <Section title={t('web.point.section.revisions')}>
      <details className="group text-sm" data-testid="point-revisions">
        <summary className="flex cursor-pointer items-center gap-2 font-medium marker:content-none [&::-webkit-details-marker]:hidden">
          <Chevron />
          <span>{label('points.view.revised_summary', { count: items.length })}</span>
        </summary>
        <ul className="mt-3 grid gap-4 border-t border-stone-200 pt-3 dark:border-stone-700">
          {items.map((rev, idx) => {
            const prevEntries = REVISION_FIELD_ORDER.filter((k) => k in rev.previous).map(
              (k) => [k, rev.previous[k]] as const,
            );
            return (
              <li key={`${rev.ts}-${idx}`} className="grid gap-2 text-xs">
                <p className="muted font-mono">
                  {t('web.point.revisions.meta', {
                    model: rev.model || '—',
                    time: rev.ts ? formatDate(rev.ts) : '—',
                  })}
                </p>
                {rev.changes.length > 0 && (
                  <div>
                    <p className="label">{t('web.point.revisions.changes')}</p>
                    <ul className="mt-1 grid gap-1.5">
                      {rev.changes.map((c, j) => (
                        <li key={j} className="rounded border border-stone-200 px-2.5 py-1.5 dark:border-stone-700">
                          <p>
                            <span className="font-medium">{t('web.point.revisions.objection')}:</span> {c.objection}
                          </p>
                          <p className="mt-0.5">
                            <span className="font-medium">{t('web.point.revisions.response')}:</span> {c.response}
                          </p>
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
                {prevEntries.length > 0 && (
                  <div>
                    <p className="label">{t('web.point.revisions.earlier_fields')}</p>
                    <dl className="mt-1 grid gap-1">
                      {prevEntries.map(([field, val]) => (
                        <div key={field}>
                          <dt className="muted font-medium">{tryT(`web.point.revisions.field.${field}`) ?? field}</dt>
                          <dd className="whitespace-pre-line">
                            {Array.isArray(val) ? val.join(', ') : String(val ?? '')}
                          </dd>
                        </div>
                      ))}
                    </dl>
                  </div>
                )}
                {rev.check ? (
                  <ReviewDefectList check={rev.check} />
                ) : rev.reviews.length > 0 && (
                  <div>
                    <p className="label">{t('web.point.revisions.first_reviews')}</p>
                    <ul className="mt-1 grid gap-1">
                      {rev.reviews.map((r, j) => (
                        <li key={j}>
                          <Badge tone={r.passed ? 'success' : 'danger'}>
                            {t(r.passed ? 'web.point.revisions.review_pass' : 'web.point.revisions.review_fail')}
                          </Badge>{' '}
                          <span className="font-mono">{r.model}</span>
                          {r.rationale && <span className="muted block mt-0.5">{r.rationale}</span>}
                        </li>
                      ))}
                    </ul>
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      </details>
    </Section>
  );
}

/**
 * Export a writing package of this point (`POST …/papers:pack`, zip into the workspace's
 * `papers/packs/`): cards, verified references only, linked runs (void ones left out), the target's
 * requirements and an outline skeleton. Shows where it was written, a download link and the warnings.
 */
function WritingPack({ ws, point: p }: { ws: WorkspaceId; point: ResearchPoint }) {
  const { t } = useT();
  const errorText = useErrorText();
  const exportPack = useExportPack(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const [result, setResult] = useState<PackResult | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const verified = packVerified(p);
  const run = () => {
    if (readOnly) return;
    setFailure(null);
    exportPack.mutate(
      { points: [p.id], zip: true },
      { onSuccess: (res) => setResult(res), onError: (err) => setFailure(errorText(err)) },
    );
  };
  return (
    <Section title={t('web.point.section.writing_pack')}>
      <p className="text-sm leading-relaxed break-words">{t('web.point.pack.intro')}</p>
      {!verified && (
        <p className={`mt-2 rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`} data-testid="pack-unverified">
          {t('web.point.pack.unverified')}
        </p>
      )}
      <button type="button" className="btn btn-sm mt-3" onClick={run} disabled={exportPack.isPending || readOnly} title={readOnly ? hint : undefined} aria-busy={exportPack.isPending}>
        {t('web.point.pack.export')}
      </button>
      {failure && (
        <p role="alert" className={`mt-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
          {failure}
        </p>
      )}
      {result && <PackResultView ws={ws} result={result} />}
      <p className="muted mt-3 text-xs">{t('web.point.pack.cli_hint', { id: p.id })}</p>
    </Section>
  );
}

/**
 * Papers that build on this point, and "Start a paper" (paper project + writing job, plan §5.11): the
 * outline comes first and waits for the user's confirmation.
 */
function PointPapers({ ws, point: p }: { ws: WorkspaceId; point: ResearchPoint }) {
  const { t } = useT();
  const papers = usePapers(ws, true);
  const { readOnly, hint } = useReadOnly(ws);
  const [creating, setCreating] = useState(false);
  const mine = (papers.data ?? []).filter((x) => x.points.includes(p.id));
  const base = `/w/${encodeURIComponent(ws)}`;
  return (
    <Section title={t('web.point.section.papers')}>
      {mine.length === 0 ? (
        <p className="text-sm leading-relaxed break-words">{t('web.point.papers.none')}</p>
      ) : (
        <ul className="grid gap-2 text-sm" aria-label={t('web.point.section.papers')}>
          {mine.map((x) => (
            <li key={x.id} className="flex flex-wrap items-center gap-2">
              <span className="muted font-mono text-xs">{x.id}</span>
              <Link to={`${base}/papers/${encodeURIComponent(x.id)}`}>{x.title}</Link>
              <PaperStatusBadge status={x.status} />
            </li>
          ))}
        </ul>
      )}
      {!packVerified(p) && (
        <p className={`mt-2 rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`}>{t('web.point.papers.unverified')}</p>
      )}
      <button type="button" className="btn btn-sm btn-primary mt-3" onClick={() => setCreating(true)} disabled={readOnly} title={readOnly ? hint : undefined}>
        {t('web.point.papers.start')}
      </button>
      {creating && <NewPaperDialog ws={ws} points={[p.id]} defaultTitle={p.title} onClose={() => setCreating(false)} />}
    </Section>
  );
}

/**
 * Runs imported for this point (read-only; `orange run import` / `orange run mark` change them).
 * Void runs are struck through: their numbers can never be cited.
 */
function Runs({ ws, pointId }: { ws: WorkspaceId; pointId: string }) {
  const { t, label, formatNumber } = useT();
  const runs = useRuns(ws, pointId);
  return (
    <Section title={t('web.point.section.runs')}>
      {runs.isPending ? (
        <Loading />
      ) : runs.isError ? (
        <ErrorState error={runs.error} onRetry={() => void runs.refetch()} />
      ) : runs.data.length === 0 ? (
        <EmptyState>{t('web.point.runs.none')}</EmptyState>
      ) : (
        <ul className="grid gap-3 text-sm" aria-label={t('web.point.section.runs')}>
          {runs.data.map((r) => {
            const metrics = Object.entries(r.metrics).slice(0, 3);
            return (
              <li key={r.id} className="rounded-md border border-stone-200 px-3 py-2 dark:border-stone-700" data-testid={`run-${r.id}`}>
                <div className="flex flex-wrap items-center gap-1.5">
                  <Link to={`/w/${encodeURIComponent(ws)}/runs/${encodeURIComponent(r.id)}`} className={`font-mono ${r.citable ? '' : 'line-through'}`}>{r.id}</Link>
                  <span className="muted font-mono text-xs">{r.experiment_id}</span>
                  <Badge tone={r.status === 'succeeded' ? 'success' : r.status === 'failed' ? 'danger' : 'neutral'}>{label(`compute.run_status.${r.status}`)}</Badge>
                  {r.mark === 'for_paper' && <Badge tone="accent">{label('compute.mark.for_paper')}</Badge>}
                  {r.mark === 'void' && <Badge tone="danger">{label('compute.mark.void')}</Badge>}
                  <Badge tone={r.provenance === 'complete' ? 'success' : 'warning'} title={r.provenance === 'partial' ? r.missing_provenance.map((f) => label(`compute.provenance.field.${f}`)).join(', ') : undefined}>
                    {t('web.point.runs.provenance', { value: label(`compute.provenance.${r.provenance}`) })}
                  </Badge>
                </div>
                {metrics.length > 0 && (
                  <p className="mt-1 font-mono text-xs">
                    {metrics.map(([k, v]) => `${k} = ${formatNumber(v, { maximumSignificantDigits: 4 })}`).join(' · ')}
                  </p>
                )}
                {r.backend_host && <p className="muted mt-1 text-xs">{t('web.point.runs.computed_on', { host: r.backend_host })}</p>}
                {r.mark === 'void' && r.mark_reason && <p className="muted mt-1 text-xs">{t('web.point.runs.void_reason', { reason: r.mark_reason })}</p>}
              </li>
            );
          })}
        </ul>
      )}
      <p className="muted mt-3 text-xs">
        <Link to={`/w/${encodeURIComponent(ws)}/runs?point=${encodeURIComponent(pointId)}`}>{t('web.runs.open_in_experiments')}</Link>
        {' — '}
        {t('web.runs.marked_there')}
      </p>
    </Section>
  );
}

function History({ point }: { point: ResearchPoint }) {
  const tr = useT();
  const { t, label, formatDate } = tr;
  const items = [...point.history].sort((a, b) => (b.ts ?? '').localeCompare(a.ts ?? ''));
  return (
    <Section title={t('web.point.section.history')}>
      {items.length === 0 ? (
        <EmptyState>{t('web.point.no_history')}</EmptyState>
      ) : (
        <ol className="relative ml-2 border-l border-stone-200 dark:border-stone-700">
          {items.map((h, i) => (
            <li key={`${h.ts}-${i}`} className="mb-4 ml-4 last:mb-0">
              <span className="absolute -left-1.5 mt-1.5 h-3 w-3 rounded-full border-2 border-white bg-accent-500 dark:border-stone-900" aria-hidden="true" />
              <time className="muted block text-xs" dateTime={h.ts}>
                {formatDate(h.ts)}
              </time>
              <p className="text-sm">
                {h.from && h.to && h.from !== h.to ? (
                  <>
                    {label(`points.status.${h.from}`)} → <strong>{label(`points.status.${h.to}`)}</strong>
                  </>
                ) : (
                  <strong>{label(`points.action.${h.action}`)}</strong>
                )}
                <span className="muted"> · {actorText(h.actor, tr)}</span>
              </p>
              {h.reason && <p className="muted text-xs">{historyReason(h.reason, tr)}</p>}
            </li>
          ))}
        </ol>
      )}
    </Section>
  );
}

const REASON_CODE = /^[a-z][a-z0-9_]*$/;

/**
 * A history reason: internal codes (`verify_mode_auto`, `selected`, `passed,mve_fallback_reasoning`
 * …) are localized like the generated point.md does (`points.transition_reason.*`,
 * `points.archive_reason.*`, `explore.reason.*`); free text (a reason the user typed) is shown as is.
 */
export function historyReason(reason: string, { tryT, locale }: Pick<Translator, 'tryT' | 'locale'>): string {
  const codes = reason.split(',').map((c) => c.trim()).filter(Boolean);
  if (codes.length === 0 || !codes.every((c) => REASON_CODE.test(c))) return reason;
  const texts = codes.map(
    (code) =>
      tryT(`points.transition_reason.${code}`) ??
      tryT(`points.archive_reason.${code}`) ??
      tryT(`explore.reason.${code}`) ??
      tryT(`points.stale_reason.${code}`) ??
      code,
  );
  return texts.join(locale.startsWith('zh') ? '；' : '; ');
}

function actorText(actor: EventActor, { t, roleLabel }: Translator): string {
  if (actor.kind === 'user') return t('common.actor.user');
  if (actor.kind === 'agent') return t('common.actor.agent', { name: roleLabel(actor.id) });
  return t('common.actor.system');
}

/**
 * The user's review of a disputed score (plan §5.3: judges more than 1 point apart): the judges'
 * rationales and the anchors of the dimension, then keep the mean or set a value; the note is required.
 */
function ScoreReviewDialog({ ws, point, dim, onClose }: { ws: WorkspaceId; point: ResearchPoint; dim: ScoreDimension; onClose: () => void }) {
  const { t, label, tryT, formatNumber } = useT();
  const errorText = useErrorText();
  const review = useReviewScore(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const score = point.scores[dim];
  const mean = score?.value ?? 0;
  const [keep, setKeep] = useState(true);
  const [value, setValue] = useState(String(Math.round(mean * 10) / 10));
  const [note, setNote] = useState('');
  const [failure, setFailure] = useState<string | null>(null);
  const noteId = useId();
  const valueId = useId();
  const formId = `review-${point.id}-${dim}`;
  const parsed = Number(value);
  const valid = note.trim() !== '' && (keep || (value.trim() !== '' && Number.isFinite(parsed) && parsed >= 0 && parsed <= 5));
  const anchors = [0, 1, 2, 3, 4, 5].map((n) => tryT(`points.anchor.${dim}.${n}`)).filter((x): x is string => Boolean(x));
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (readOnly || !valid) return;
    setFailure(null);
    review.mutate(
      { point, dimension: dim, note: note.trim(), ...(keep ? {} : { value: parsed }) },
      {
        onSuccess: () => onClose(),
        onError: (err) => setFailure(isStaleConflict(err) ? t('web.points.conflict') : errorText(err)),
      },
    );
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.point.review.title', { dim: label(`points.dimension.${dim}`) })}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={!valid || review.isPending || readOnly} title={readOnly ? hint : undefined} aria-busy={review.isPending}>
            {t('web.point.review.submit')}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} className="grid gap-3 text-sm">
        <p className="muted">{t('web.point.review.intro', { mean: formatNumber(mean, { maximumFractionDigits: 2 }) })}</p>
        <ul className="grid gap-1 text-xs">
          {(score?.judges ?? []).map((j) => (
            <li key={`${j.model}-${j.value}`}>
              <span className="font-mono">{j.model}</span> — <strong>{j.value}</strong>
              {j.rationale && <span className="muted">: {j.rationale}</span>}
            </li>
          ))}
        </ul>
        {anchors.length > 0 && (
          <details>
            <summary className="cursor-pointer text-xs">{t('web.point.review.anchors')}</summary>
            <ol start={0} className="mt-1 list-decimal pl-5 text-xs">
              {anchors.map((a) => (
                <li key={a}>{a}</li>
              ))}
            </ol>
          </details>
        )}
        <fieldset className="grid gap-1.5">
          <legend className="label">{t('web.point.review.choice')}</legend>
          <label className="flex items-center gap-2">
            <input type="radio" name={`${formId}-keep`} checked={keep} onChange={() => setKeep(true)} />
            <span>{t('web.point.review.keep', { mean: formatNumber(mean, { maximumFractionDigits: 2 }) })}</span>
          </label>
          <label className="flex items-center gap-2">
            <input type="radio" name={`${formId}-keep`} checked={!keep} onChange={() => setKeep(false)} />
            <span>{t('web.point.review.set')}</span>
          </label>
          {!keep && (
            <div>
              <label htmlFor={valueId} className="label">
                {t('web.point.review.value')}
              </label>
              <input
                id={valueId}
                type="number"
                min={0}
                max={5}
                step={0.5}
                className="input w-28"
                value={value}
                onChange={(e) => setValue(e.target.value)}
              />
            </div>
          )}
        </fieldset>
        <div>
          <label htmlFor={noteId} className="label">
            {t('web.point.review.note')}
          </label>
          <textarea id={noteId} className="input min-h-16 w-full" value={note} onChange={(e) => setNote(e.target.value)} required maxLength={2000} />
        </div>
        {failure && (
          <p role="alert" className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
            {failure}
          </p>
        )}
      </form>
    </Dialog>
  );
}
