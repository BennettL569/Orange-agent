import { useState } from 'react';
import {
  isApiError,
  type DefectCheck,
  type PointStatus,
  type ReasoningCheck,
  type ReasoningReview,
  type ResearchPoint,
  type ReviewDefect,
  type WorkspaceId,
} from '@orange/sdk';
import { useMarkFix } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT, type Translator } from '../i18n/useT';
import { Badge, Section, TONE_CLASSES } from './ui';

/** Concluded statuses from which a point can be verified again. */
const REVERIFIABLE: readonly PointStatus[] = ['verified', 'below_bar', 'rejected', 'inconclusive'];

function codeText(code: string, prefix: string, tryT: Translator['tryT']): string {
  return tryT(`${prefix}.${code}`) ?? code;
}

/** Same rule as core `dispute_key` (orange_core/points/model.py). */
function disputeKey(defect: ReviewDefect): string | null {
  if (defect.severity !== 'fatal') return null;
  if (defect.check?.verdict === 'does_not_hold') return 'points.review.disputed';
  return defect.check?.verdict === 'repairable' ? 'points.review.disputed_repairable' : null;
}

function SecondOpinion({ check }: { check: DefectCheck }) {
  const { t, tryT } = useT();
  return (
    <div className="mt-2">
      <p className="label">{t('points.review.second_opinion', { family: check.family })}</p>
      <p className="text-sm">{codeText(check.verdict, 'points.review.verdict', tryT)}</p>
      <p className="muted font-mono text-xs break-all">{check.model}</p>
      {check.reasoning && <p className="mt-1 text-sm whitespace-pre-line">{check.reasoning}</p>}
      {check.repair && (
        <p className="mt-1 text-sm">
          <span className="font-medium">{t('points.review.repair')}:</span> {check.repair}
        </p>
      )}
    </div>
  );
}

function DefectDetails({ defect }: { defect: ReviewDefect }) {
  const { t, tryT } = useT();
  const dispute = disputeKey(defect);
  return (
    <>
      <div className="muted mt-1 flex flex-wrap gap-x-2 gap-y-1 text-xs">
        <span className="font-mono">{defect.id}</span>
        <span>{codeText(defect.kind, 'points.review.kind', tryT)}</span>
        <span>{t('points.review.raised_by', { families: defect.raised_by.join(t('points.view.list_separator')) })}</span>
      </div>
      {/* `no_repair` is said by the repair line below */}
      {defect.note && defect.note !== 'no_repair' && <p className="muted mt-1 text-xs">{codeText(defect.note, 'points.review.note', tryT)}</p>}
      {dispute && (
        <p className={`mt-2 rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`} data-testid={`disputed-${defect.id}`}>
          {t(dispute)}
        </p>
      )}
      {defect.proof && (
        <div className="mt-2">
          <p className="label">{t('points.review.proof')}</p>
          <p className="text-sm whitespace-pre-line">{defect.proof}</p>
        </div>
      )}
      {(defect.work_key || defect.quote) && (
        <div className="mt-2">
          <p className="label">{t('points.review.source')}</p>
          {defect.work_key && <p className="font-mono text-xs break-all">{defect.work_key}</p>}
          {defect.quote && (
            <blockquote className="muted mt-1 border-l-2 border-stone-300 pl-2 text-sm whitespace-pre-line dark:border-stone-700">
              {defect.quote}
            </blockquote>
          )}
        </div>
      )}
      {/* "no repair named" only when the second opinion names none either */}
      {defect.state === 'todo' && (defect.repair || !defect.check?.repair) && (
        <p className="mt-1 text-sm">
          <span className="font-medium">{t('points.review.repair')}:</span> {defect.repair || t('points.review.no_repair')}
        </p>
      )}
      {defect.check && <SecondOpinion check={defect.check} />}
    </>
  );
}

export function ReviewDefectList({
  check,
  onMark,
  readOnly = false,
  readOnlyHint,
  pendingId,
}: {
  check: ReasoningCheck;
  onMark?: (defect: ReviewDefect, done: boolean) => void;
  readOnly?: boolean;
  readOnlyHint?: string;
  pendingId?: string | null;
}) {
  const { t } = useT();
  const groups = (['fatal', 'undecided', 'todo'] as const).map((state) => ({
    state,
    items: check.defects.filter((d) => d.state === state),
  }));
  return (
    <div className="grid gap-4">
      {groups.map(({ state, items }) =>
        state !== 'todo' && items.length === 0 ? null : (
          <section key={state} aria-label={t(`points.review.group.${state}`)} data-testid={`review-group-${state}`}>
            <h3 className="mb-2 text-sm font-semibold">{t(`points.review.group.${state}`)}</h3>
            {items.length === 0 ? (
              <p className="muted text-sm">{t('points.review.none_to_fix')}</p>
            ) : (
              <ul className="grid gap-3">
                {items.map((defect) => (
                  <li key={defect.id} className="rounded-md border border-stone-200 px-3 py-2 dark:border-stone-700" data-testid={`defect-${defect.id}`}>
                    {state === 'todo' && onMark ? (
                      <label className="flex items-start gap-2 text-sm font-medium">
                        <input
                          type="checkbox"
                          className="mt-0.5"
                          checked={defect.done}
                          disabled={readOnly || pendingId === defect.id}
                          title={readOnly ? readOnlyHint : undefined}
                          aria-label={t('web.point.review.fix_aria', { item: defect.id })}
                          onChange={(e) => onMark(defect, e.target.checked)}
                        />
                        <span>{defect.statement}</span>
                      </label>
                    ) : (
                      // a revision's history: an item ticked off before the revision stays marked
                      <p className={`text-sm font-medium${defect.done ? ' line-through' : ''}`}>{defect.statement}</p>
                    )}
                    <DefectDetails defect={defect} />
                  </li>
                ))}
              </ul>
            )}
          </section>
        ),
      )}
    </div>
  );
}

function ReviewFolded({ check, reviews }: { check: ReasoningCheck; reviews: ReasoningReview[] }) {
  const { t, tryT } = useT();
  return (
    <>
      {reviews.some((r) => r.rationale) && (
        <details className="text-sm" data-testid="review-arguments">
          <summary className="cursor-pointer font-medium">{t('points.review.arguments')}</summary>
          <ul className="mt-2 grid gap-2">
            {reviews.map((review, i) => (
              <li key={`${review.model}-${i}`}>
                <span className="font-mono text-xs break-all">{review.model}</span> <span className="muted text-xs">({review.family})</span>
                {review.rationale && <p className="mt-0.5 whitespace-pre-line">{review.rationale}</p>}
              </li>
            ))}
          </ul>
        </details>
      )}
      {check.counterexamples.length > 0 && (
        <details className="text-sm" data-testid="review-counterexamples">
          <summary className="cursor-pointer font-medium">{t('points.review.counterexamples')}</summary>
          <ul className="mt-2 grid gap-2">
            {check.counterexamples.map((counterexample, i) => (
              <li key={`${counterexample.family}-${i}`}>
                <span className="muted text-xs">{counterexample.family} · {codeText(counterexample.effect, 'points.review.effect', tryT)}</span>
                <p className="mt-0.5 whitespace-pre-line">{counterexample.case}</p>
              </li>
            ))}
          </ul>
        </details>
      )}
    </>
  );
}

function EarlierReviews({ reviews }: { reviews: ReasoningReview[] }) {
  const { t } = useT();
  return (
    <ul className="grid gap-2 text-sm" data-testid="earlier-reviews">
      {reviews.map((review, i) => (
        <li key={`${review.model}-${i}`}>
          <Badge tone={review.passed ? 'success' : 'danger'}>
            {t(review.passed ? 'web.point.revisions.review_pass' : 'web.point.revisions.review_fail')}
          </Badge>{' '}
          <span className="font-mono text-xs break-all">{review.model}</span>
          {review.rationale && <p className="muted mt-0.5 whitespace-pre-line">{review.rationale}</p>}
        </li>
      ))}
    </ul>
  );
}

export function PointReview({ ws, point }: { ws: WorkspaceId; point: ResearchPoint }) {
  const { t, tryT } = useT();
  const markFix = useMarkFix(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const [failure, setFailure] = useState<string | null>(null);
  const check = point.reasoning_check ?? null;
  const reviews = point.reasoning_reviews ?? [];
  if (!check && !point.earlier_review_rule) return null;

  const openFixes = point.open_fixes ?? check?.defects.filter((d) => d.state === 'todo' && !d.done).length ?? 0;
  // a verification under way makes a new list, so the server refuses ticks until it is done
  const busy = point.status === 'queued' || point.status === 'verifying';
  const revised = Boolean(point.revision_pending) && point.evidence_type !== 'experiment' && !busy;
  const mark = (defect: ReviewDefect, done: boolean) => {
    if (readOnly || busy) return;
    setFailure(null);
    markFix.mutate(
      { point, defectId: defect.id, done },
      {
        onError: (error) => {
          if (isApiError(error) && error.isConflict) {
            setFailure(t('web.points.conflict'));
          } else if (isApiError(error) && error.code === 'point.fix_refused') {
            const reason = typeof error.details.reason === 'string' ? error.details.reason : '';
            setFailure((tryT(`points.fix_error.${reason}`) ?? reason) || t('web.point.review.fix_failed'));
          } else {
            setFailure(t('web.point.review.fix_failed'));
          }
        },
      },
    );
  };

  return (
    <Section title={t('points.review.heading')}>
      {check ? (
        <div className="grid gap-4">
          <div>
            {revised && point.status !== 'verified' && (
              <p className="mb-1 text-sm" data-testid="review-revised">
                {t('points.review.revision_unchecked')}
              </p>
            )}
            <p className="text-sm font-medium" data-testid="review-outcome">
              {/* "no fatal flaw" was said of the text before the revision */}
              {revised && point.status === 'verified'
                ? t('points.review.revision_unchecked')
                : (tryT(`points.review.outcome.${check.outcome}`, { n: openFixes }) ?? check.outcome)}
            </p>
            <p className="muted mt-1 text-xs">{t('points.review.limit')}</p>
          </div>
          <ReviewDefectList
            check={check}
            onMark={mark}
            readOnly={readOnly || busy}
            readOnlyHint={readOnly ? hint : t('points.fix_error.busy')}
            pendingId={markFix.isPending ? markFix.variables?.defectId : null}
          />
          <ReviewFolded check={check} reviews={reviews} />
        </div>
      ) : (
        <div className="grid gap-3">
          <p className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="earlier-review-rule">
            {t('points.review.earlier_rule')}
            {REVERIFIABLE.includes(point.status) && ` ${t('points.review.earlier_rule_verify')}`}
          </p>
          <EarlierReviews reviews={reviews} />
        </div>
      )}
      {failure && (
        <p role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
          {failure}
        </p>
      )}
    </Section>
  );
}
