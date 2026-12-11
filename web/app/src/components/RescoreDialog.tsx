import type { WorkspaceId } from '@orange/sdk';
import { useRescore, useRescorePlan } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { useToast } from './Toasts';
import { Dialog, ErrorState, Loading, TONE_CLASSES, useErrorText } from './ui';

/**
 * Re-score points whose scores use an older rubric (plan §5.20): shows what would be re-scored, what
 * is skipped and why, and the cost estimate (`POST …/points:rescore {dry_run: true}`) before the
 * user starts the job. The estimate is the ledger median of earlier judge / novelty calls, else the
 * catalog price; "unknown" when neither exists - never a guess.
 */
export function RescoreDialog({ ws, ids, onClose }: { ws: WorkspaceId; ids?: string[]; onClose: () => void }) {
  const { t, formatNumber } = useT();
  const toast = useToast();
  const errorText = useErrorText();
  const plan = useRescorePlan(ws, ids, true);
  const rescore = useRescore(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const data = plan.data;
  const count = data?.point_ids.length ?? 0;
  const amount = data?.estimate.amount;
  const cost =
    amount === null || amount === undefined
      ? t('web.points.rescore.cost_unknown')
      : t('web.points.rescore.cost', { amount: formatNumber(amount, { maximumFractionDigits: 2 }), currency: data?.estimate.currency ?? '' });
  const skipped = Object.entries(data?.skipped ?? {});
  const start = () => {
    if (readOnly) return;
    rescore.mutate(data?.point_ids ?? [], {
      onSuccess: (job) => {
        toast.push({ kind: 'success', message: t('web.points.rescore.started', { count, id: job.id }) });
        onClose();
      },
    });
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.points.rescore.title')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={start}
            disabled={readOnly || !data || count === 0 || rescore.isPending}
            title={readOnly ? hint : undefined}
            aria-busy={rescore.isPending}
            data-testid="rescore-start"
          >
            {t('web.points.rescore.submit', { count })}
          </button>
        </>
      }
    >
      <div className="grid gap-3 text-sm">
        <p className="muted">{t('web.points.rescore.intro')}</p>
        {plan.isPending ? (
          <Loading />
        ) : plan.isError ? (
          <ErrorState error={plan.error} onRetry={() => void plan.refetch()} />
        ) : (
          <>
            <p data-testid="rescore-summary">
              {count === 0 ? t('web.points.rescore.nothing') : t('web.points.rescore.summary', { count, cost })}
            </p>
            {count > 0 && <p className="muted font-mono text-xs">{data?.point_ids.join(', ')}</p>}
            {skipped.length > 0 && (
              <ul className="muted list-disc pl-5 text-xs">
                {skipped.map(([id, reason]) => (
                  <li key={id}>{t('web.points.rescore.skipped', { id, reason: t(`web.points.rescore.skip.${reason}`) })}</li>
                ))}
              </ul>
            )}
          </>
        )}
        {rescore.isError && (
          <p role="alert" className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
            {errorText(rescore.error)}
          </p>
        )}
      </div>
    </Dialog>
  );
}
