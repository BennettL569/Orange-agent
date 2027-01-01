import { useState } from 'react';
import { useT } from '../../i18n/useT';
import { planProblems, problemText } from '../../lib/plan';
import { isStaleConflict, TONE_CLASSES, useErrorText } from '../ui';

/** One change of the page: whether it runs, and why it failed. */
export function useChange() {
  const [busy, setBusy] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const run = async (change: () => Promise<unknown>): Promise<boolean> => {
    setBusy(true);
    setFailure(null);
    try {
      await change();
      return true;
    } catch (error) {
      setFailure(error);
      return false;
    } finally {
      setBusy(false);
    }
  };
  return { busy, failure, run };
}

/** Why an answer or a verdict was not saved; the entries that need a correction by their names. */
export function PlanFailure({ error }: { error: unknown }) {
  const tr = useT();
  const { t, label } = tr;
  const errorText = useErrorText();
  if (error === null) return null;
  return (
    <div role="alert" className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
      <p>{isStaleConflict(error) ? t('web.plan.conflict.answer') : errorText(error)}</p>
      {planProblems(error).map((p) => {
        // reason, runs.R0004.datasets, values.<metric>.1.name
        const path = p.field.split('.');
        const field = label(`plans.field.${path.at(-1)}`);
        return <p key={p.field}>{`${path[0] === 'runs' ? `${path[1]}, ` : ''}${field}: ${problemText(tr, p)}`}</p>;
      })}
    </div>
  );
}
