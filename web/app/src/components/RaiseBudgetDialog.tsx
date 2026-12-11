import { useEffect, useId, useState, type FormEvent } from 'react';
import type { Job, WorkspaceId } from '@orange/sdk';
import { useBudget, useJobControl, useRaiseBudget } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useToast } from './Toasts';
import { Dialog, Field, TONE_CLASSES, useErrorText } from './ui';
import { useT } from '../i18n/useT';

/**
 * "Add budget and continue" (plan §5.9): raise a job's or the project's limit, then resume the job.
 * In point mode it raises one point's budget (in the project currency) and reports whether the point
 * continued. A refused resume (the other scope is still used up) keeps the dialog open with the error
 * inline so the other scope can be raised too.
 */
export function RaiseBudgetDialog({
  ws,
  open,
  onClose,
  job,
  pointId,
  resume = false,
}: {
  ws: WorkspaceId;
  open: boolean;
  onClose: () => void;
  /** Job mode: the job whose budget (or the project's) is raised. */
  job?: Job;
  /** Point mode: raise this point's budget. */
  pointId?: string;
  /** Job mode: resume the job after raising (a budget-paused job); false for an active job's "Add budget". */
  resume?: boolean;
}) {
  const { t, formatMoney } = useT();
  const budget = useBudget(ws);
  const raise = useRaiseBudget(ws);
  const control = useJobControl(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const amountId = useId();
  const [scope, setScope] = useState<'job' | 'project'>('project');
  const [amount, setAmount] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [pending, setPending] = useState(false);

  const projectCurrency = budget.data?.currency ?? 'CNY';
  const p = job?.progress;
  const jobCurrency = p?.currency ?? projectCurrency;
  const jobHasLimit = p?.budget != null;
  const projectHasLimit = budget.data?.limit != null;
  const jobExhausted = jobHasLimit && p!.spent >= p!.budget!;

  useEffect(() => {
    if (!open) return;
    setAmount('');
    setError(null);
    setScope(jobHasLimit && jobExhausted ? 'job' : projectHasLimit ? 'project' : 'job');
    // re-initialise each time the dialog opens
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [open]);

  const scopes: ('job' | 'project')[] = [
    ...(jobHasLimit ? (['job'] as const) : []),
    ...(projectHasLimit ? (['project'] as const) : []),
  ];
  // the scope actually used: covers the budget query finishing after the dialog opened
  const effectiveScope = scopes.includes(scope) ? scope : scopes[0];
  const currency = pointId ? projectCurrency : effectiveScope === 'job' ? jobCurrency : projectCurrency;

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (readOnly) return;
    const value = Number(amount);
    if (!(value > 0)) return;
    if (!pointId && scopes.length === 0) return; // nothing to raise (the button is disabled too)
    setError(null);
    setPending(true);
    try {
      if (pointId) {
        const res = await raise.mutateAsync({ scope: 'point', scope_id: pointId, amount: value, currency: projectCurrency });
        const resumed = res.resumed_points?.includes(pointId) ?? false;
        toast.push({
          kind: resumed ? 'success' : 'warning',
          message: t(resumed ? 'web.budget.point_resumed' : 'web.budget.point_still_exhausted', { id: pointId }),
        });
        onClose();
        return;
      }
      await raise.mutateAsync({
        scope: effectiveScope!,
        scope_id: effectiveScope === 'job' ? job!.id : undefined,
        amount: value,
        currency,
      });
      if (resume && job) {
        try {
          await control.mutateAsync({ jid: job.id, control: 'resume' });
        } catch (err) {
          setError(errorText(err)); // the other scope is still used up: keep the dialog open
          return;
        }
      }
      toast.push({ kind: 'success', message: t('web.budget.raised') });
      onClose();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setPending(false);
    }
  };

  const money = (v: number | null | undefined, cur: string) => (v == null ? '—' : formatMoney(v, cur));

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={t('web.budget.raise_title')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose} disabled={pending}>
            {t('common.cancel')}
          </button>
          <button type="submit" form="raise-budget" className="btn btn-primary" disabled={readOnly || pending || !(Number(amount) > 0) || (!pointId && scopes.length === 0)} title={readOnly ? hint : undefined}>
            {t(resume ? 'web.budget.raise_and_continue' : 'web.budget.raise')}
          </button>
        </>
      }
    >
      <form id="raise-budget" onSubmit={submit}>
        {job && p && (
          <p className="mb-2 text-sm" data-testid="raise-job-budget">
            {t('web.budget.job_budget', { id: job.id })}{' '}
            <span className="tabular-nums">
              {money(p.spent, jobCurrency)} / {money(p.budget, jobCurrency)}
            </span>
          </p>
        )}
        {budget.data && (
          <p className="mb-3 text-sm" data-testid="raise-project-budget">
            {t('web.budget.project_budget')}{' '}
            <span className="tabular-nums">
              {money(budget.data.spent, projectCurrency)} / {money(budget.data.limit, projectCurrency)}
            </span>
          </p>
        )}
        {!pointId && scopes.length === 1 && (
          <p role="status" className="muted mb-3 text-sm" data-testid="raise-scope-only">
            {t('web.budget.scope_only', { scope: effectiveScope })}
          </p>
        )}
        {!pointId && scopes.length === 0 && (
          <p role="status" className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="raise-no-scope">
            {t('web.budget.no_scope')}
          </p>
        )}
        {!pointId && scopes.length > 1 && (
          <fieldset className="mb-3">
            <legend className="label mb-1">{t('web.budget.scope')}</legend>
            {scopes.map((s) => (
              <label key={s} className="mb-1 flex items-center gap-2 text-sm" htmlFor={`raise-scope-${s}`}>
                <input
                  id={`raise-scope-${s}`}
                  type="radio"
                  name="raise-scope"
                  checked={effectiveScope === s}
                  disabled={pending}
                  onChange={() => setScope(s)}
                />
                <span>{t(`web.budget.scope_${s}`)}</span>
              </label>
            ))}
          </fieldset>
        )}
        <Field label={t('web.budget.amount', { currency })} htmlFor={amountId}>
          <input
            id={amountId}
            type="number"
            min={0.01}
            step="any"
            className="input"
            value={amount}
            disabled={pending}
            onChange={(e) => setAmount(e.target.value)}
            required
          />
        </Field>
        {error && (
          <p role="alert" className={`mt-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`} data-testid="raise-error">
            {error}
          </p>
        )}
      </form>
    </Dialog>
  );
}
