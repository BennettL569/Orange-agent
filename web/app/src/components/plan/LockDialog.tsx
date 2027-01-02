import { useId, useState } from 'react';
import { useIsFetching } from '@tanstack/react-query';
import type { WorkspaceId } from '@orange/sdk';
import { qk } from '../../api/keys';
import { usePlan, type PlanWrites } from '../../api/planHooks';
import { useT } from '../../i18n/useT';
import { listed, planProblems, problemText } from '../../lib/plan';
import { useToast } from '../Toasts';
import { Dialog, isStaleConflict, TONE_CLASSES, useErrorText } from '../ui';
import { PlanSheet } from './PlanSheet';

/** Shows the whole sheet that is locked, and asks what only the user can say. */
export function LockDialog({ ws, pid, writes, onClose, onLocked }: { ws: WorkspaceId; pid: string; writes: PlanWrites; onClose: () => void; onLocked: () => void }) {
  const tr = useT();
  const { t, label } = tr;
  const toast = useToast();
  const errorText = useErrorText();
  const view = usePlan(ws, pid).data;
  // while the plan is read again, the sheet on the page may not be the one that would be locked
  const reading = useIsFetching({ queryKey: qk.plan(ws, pid) }) > 0;
  const [reason, setReason] = useState('');
  const [count, setCount] = useState(false);
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const ids = useId();
  if (!view) return null;
  const version = view.versions.length + 1;
  const started = view.comparison?.started ?? [];
  const earlier = view.earlier_runs.length;
  const [refused] = planProblems(failure);

  const lock = async () => {
    setBusy(true);
    setFailure(null);
    try {
      const now = await writes.lock(view, { reason: reason.trim(), count_earlier_runs: version === 1 && count });
      toast.push({ kind: 'success', message: t('web.plan.lock.done', { version: now.current!.version }) });
      onClose();
      onLocked();
    } catch (error) {
      setFailure(error);
      setBusy(false);
    }
  };

  return (
    <Dialog
      open
      wide
      title={t('web.plan.lock.title', { version })}
      onClose={onClose}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="button" className="btn btn-primary" disabled={busy || reading || (version > 1 && !reason.trim())} aria-busy={busy} onClick={() => void lock()}>
            {t('web.plan.lock.submit', { version })}
          </button>
        </>
      }
    >
      <div className="grid min-w-0 grid-cols-1 gap-4 text-sm">
        {/* a region that scrolls has to be reachable with the keyboard */}
        <div role="region" aria-label={t('web.plan.sheet.title')} tabIndex={0} className="max-h-[50vh] min-w-0 overflow-auto rounded-md border border-stone-200 px-4 py-2 dark:border-stone-700">
          <PlanSheet ws={ws} pid={pid} version="draft" />
        </div>
        {version === 1 && earlier > 0 && (
          <fieldset className="grid gap-2">
            <legend className="label">{t('web.plan.lock.earlier', { runs: listed(tr, view.earlier_runs), n: earlier })}</legend>
            {[false, true].map((value) => (
              <label key={String(value)} className="flex items-start gap-2">
                <input type="radio" className="mt-1" name={`${ids}-earlier`} checked={count === value} onChange={() => setCount(value)} />
                <span>{value ? t('plans.lock.count') : t('plans.lock.leave_out', { n: earlier })}</span>
              </label>
            ))}
          </fieldset>
        )}
        {version > 1 && started.length > 0 && <p>{t('plans.lock.runs_before', { n: started.length, runs: listed(tr, started) })}</p>}
        {version > 1 && (
          <div>
            <label htmlFor={`${ids}-why`} className="label">
              {t('plans.lock.why')}
            </label>
            <textarea id={`${ids}-why`} className="input" rows={2} required value={reason} onChange={(e) => setReason(e.target.value)} />
          </div>
        )}
        <p>{t('plans.lock.question', { version, next: version + 1 })}</p>
        {failure !== null && (
          <p role="alert" className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
            {refused ? `${label(`plans.field.${refused.field}`)}: ${problemText(tr, refused)}` : isStaleConflict(failure) ? t('web.plan.lock.conflict') : errorText(failure)}
          </p>
        )}
      </div>
    </Dialog>
  );
}
