import { useId, useState } from 'react';
import { Link } from 'react-router';
import type { WorkspaceId } from '@orange/sdk';
import { useAssess, useAssessPlan, useVenues } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { useToast } from './Toasts';
import { Dialog, ErrorState, Loading, TONE_CLASSES, useErrorText } from './ui';
import { useOwnMark, useVenueName } from './venueNames';

/**
 * Fine venue assessment on demand (plan D11a option C, `POST …/points:assess`): the user keeps the
 * default targets (the point's primary venue, the venue given with it, then the configured targets) or
 * picks one venue / tier profile, sees what would be assessed (`dry_run`) and starts the job. The whole
 * judge panel joins the venue assessor; only the verdicts change.
 */
export function AssessVenuesDialog({ ws, ids, onClose }: { ws: WorkspaceId; ids: string[]; onClose: () => void }) {
  const { t } = useT();
  const toast = useToast();
  const errorText = useErrorText();
  const venues = useVenues(ws);
  const venueName = useVenueName(ws);
  const ownMark = useOwnMark();
  const [target, setTarget] = useState('');
  const targets = target ? [target] : undefined;
  const plan = useAssessPlan(ws, ids, targets, true);
  const assess = useAssess(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const selectId = useId();
  const data = plan.data;
  const todo = (data?.point_ids ?? []).filter((id) => (data?.targets[id] ?? []).length > 0);
  const total = todo.reduce((n, id) => n + (data?.targets[id]?.length ?? 0), 0);
  const skipped = Object.entries(data?.skipped ?? {});
  const profiles = [...(venues.data?.profiles ?? [])].sort((a, b) =>
    a.kind === b.kind ? a.name.localeCompare(b.name) : a.kind === 'venue' ? -1 : 1,
  );
  const start = () => {
    if (readOnly) return;
    assess.mutate(
      { ids: todo, targets },
      {
        onSuccess: (job) => {
          toast.push({ kind: 'success', message: t('web.points.assess.started', { count: todo.length, id: job.id }) });
          onClose();
        },
      },
    );
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.points.assess.title')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            onClick={start}
            disabled={readOnly || !data || todo.length === 0 || assess.isPending}
            title={readOnly ? hint : undefined}
            aria-busy={assess.isPending}
            data-testid="assess-start"
          >
            {t('web.points.assess.submit', { count: total })}
          </button>
        </>
      }
    >
      <div className="grid gap-3 text-sm">
        <p className="muted">{t('web.points.assess.intro')}</p>
        <label htmlFor={selectId} className="label">
          {t('web.points.assess.venue')}
        </label>
        <select id={selectId} className="input" value={target} onChange={(e) => setTarget(e.target.value)} data-testid="assess-venue">
          <option value="">{t('web.points.assess.default_targets')}</option>
          {profiles.map((p) => (
            <option key={p.id} value={p.id}>
              {ownMark(p)}
            </option>
          ))}
        </select>
        <Link className="underline" to={`/w/${ws}/venues`}>
          {t('web.venues.manage')}
        </Link>
        {plan.isPending ? (
          <Loading />
        ) : plan.isError ? (
          <ErrorState error={plan.error} onRetry={() => void plan.refetch()} />
        ) : todo.length === 0 ? (
          <p data-testid="assess-summary">{t('web.points.assess.nothing')}</p>
        ) : (
          <ul className="grid gap-1" data-testid="assess-summary">
            {todo.map((id) => (
              <li key={id}>
                <span className="font-mono text-xs">{id}</span>: {(data?.targets[id] ?? []).map(venueName).join(', ')}
              </li>
            ))}
          </ul>
        )}
        {skipped.length > 0 && (
          <ul className="muted list-disc pl-5 text-xs">
            {skipped.map(([id, reason]) => (
              <li key={id}>{t('web.points.assess.skipped', { id, reason: t(`web.points.assess.skip.${reason}`) })}</li>
            ))}
          </ul>
        )}
        <p className="muted text-xs">{t('web.points.assess.cost_note')}</p>
        {assess.isError && (
          <p role="alert" className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
            {errorText(assess.error)}
          </p>
        )}
      </div>
    </Dialog>
  );
}
