import { useState } from 'react';
import type { PlanPage, PlanQuestion, PlanValue } from '@orange/sdk';
import type { PlanWrites } from '../../api/planHooks';
import { useT } from '../../i18n/useT';
import { hasName, saidAbout, valueText } from '../../lib/plan';
import { PlanFailure, useChange } from './PlanFailure';

interface Row {
  /** `[name, split]` as JSON; '' while nothing is chosen. */
  value: string;
  dataset: string | null;
}
type Found = { name: string; split: string | null };

const keyOf = (name: string, split: string | null) => JSON.stringify([name, split]);

/** What was said about the metric, and an open row for each dataset the question is about. */
function startOf(view: PlanPage, metric: string, question: PlanQuestion | undefined): Row[] {
  const planned = view.current!.plan.datasets.map((d) => d.name);
  const said = saidAbout(view, metric)?.values;
  const before = Array.isArray(said) ? said.filter((v) => v.dataset === null || hasName(planned, v.dataset)) : [];
  const open = (v: PlanValue) => question?.kind === 'split_open' && v.split === null && question.values.some((f) => f.name === v.name);
  const rows = before.map((v) => ({ value: open(v) ? '' : keyOf(v.name, v.split), dataset: v.dataset }));
  if (rows.length && question?.kind !== 'name_open') return rows;
  const some = question && question.datasets.length > 0 && question.datasets.length < planned.length;
  return [...rows, ...(some ? question.datasets : [null]).map((dataset) => ({ value: '', dataset }))];
}

/**
 * Which values of the results are a planned metric. The answer is always sent as a whole, so the whole of
 * it is on the page, also what was said before.
 */
export function MetricValues({
  view,
  metric,
  question,
  found,
  writes,
  disabled,
  onSaved,
}: {
  view: PlanPage;
  metric: string;
  question?: PlanQuestion;
  /** The values in the results. */
  found: readonly Found[];
  writes: PlanWrites;
  disabled: boolean;
  onSaved?: () => void;
}) {
  const tr = useT();
  const { t } = tr;
  const [rows, setRows] = useState(() => startOf(view, metric, question));
  const change = useChange();
  const datasets = view.current!.plan.datasets.map((d) => d.name);
  // with one planned dataset a value may still be from another one that the run used
  const askDataset = datasets.length > 1 || rows.some((r) => r.dataset) || (view.comparison?.numbers.some((b) => b.metric === metric && b.open === 'dataset_open') ?? false);

  const splitsOf = (name: string) => [...new Set(found.filter((v) => v.name === name).map((v) => v.split ?? ''))];
  const options = new Map<string, string>();
  for (const name of [...new Set(found.map((v) => v.name))]) {
    const splits = splitsOf(name);
    if (question?.kind !== 'split_open') options.set(keyOf(name, null), valueText(tr, name, splits.length > 1 && t('web.plan.values.any_split')));
    if (question?.kind === 'split_open' || splits.length > 1) for (const s of splits) options.set(keyOf(name, s), valueText(tr, name, s || t('web.point.evidence_record.no_split')));
  }
  for (const { value } of rows)
    if (value && !options.has(value)) {
      const [name, split] = JSON.parse(value) as [string, string | null];
      options.set(value, valueText(tr, name, split));
    }

  const send = (values: PlanValue[] | 'not_measured' | null) => void change.run(() => writes.match({ values: { [metric]: values } }, view.plan_seq)).then((done) => done && onSaved?.());
  const chosen = rows.filter((r) => r.value !== '');
  const put = (n: number, next: Partial<Row>) => setRows(rows.map((r, i) => (i === n ? { ...r, ...next } : r)));
  const off = disabled || change.busy;

  return (
    <div className="grid gap-2" data-testid={`metric-values-${metric}`}>
      {options.size > 0 && rows.map((row, n) => (
        <div key={n} className="flex flex-wrap items-center gap-2">
          <select className="input w-auto max-w-full" aria-label={t('web.plan.values.value', { metric, n: n + 1 })} value={row.value} disabled={off} onChange={(e) => put(n, { value: e.target.value })}>
            <option value="">{t('web.plan.values.choose')}</option>
            {[...options].map(([value, text]) => (
              <option key={value} value={value}>{text}</option>
            ))}
          </select>
          {askDataset && (
            <select className="input w-auto max-w-full" aria-label={t('web.plan.values.dataset', { metric, n: n + 1 })} value={row.dataset ?? ''} disabled={off} onChange={(e) => put(n, { dataset: e.target.value || null })}>
              <option value="">{t('web.plan.values.all_datasets')}</option>
              {datasets.map((d) => (
                <option key={d} value={d}>{d}</option>
              ))}
            </select>
          )}
          {rows.length > 1 && (
            <button type="button" className="btn btn-sm btn-ghost" aria-label={t('web.plan.values.remove', { n: n + 1 })} disabled={off} onClick={() => setRows(rows.filter((_, i) => i !== n))}>×</button>
          )}
        </div>
      ))}
      <div className="flex flex-wrap items-center gap-2">
        {options.size > 0 && <button
          type="button"
          className="btn btn-sm btn-primary"
          disabled={off || chosen.length === 0}
          onClick={() =>
            send(chosen.map((r) => {
              const [name, split] = JSON.parse(r.value) as [string, string | null];
              return { name, split, dataset: r.dataset };
            }))
          }
        >
          {t('web.plan.values.save')}
        </button>}
        {options.size > 0 && <button type="button" className="btn btn-sm" disabled={off} onClick={() => setRows([...rows, { value: '', dataset: null }])}>{t('web.plan.values.another')}</button>}
        <button type="button" className="btn btn-sm" disabled={off} onClick={() => send('not_measured')}>{t('web.plan.values.not_measured')}</button>
        {saidAbout(view, metric) && <button type="button" className="btn btn-sm" disabled={off} onClick={() => send(null)}>{t('web.plan.values.forget')}</button>}
      </div>
      <PlanFailure error={change.failure} />
    </div>
  );
}
