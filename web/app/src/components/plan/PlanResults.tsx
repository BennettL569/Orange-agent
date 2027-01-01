import { Fragment, useEffect, useLayoutEffect, useRef, useState, type ReactNode, type RefObject } from 'react';
import { Link, useLocation } from 'react-router';
import type { PlanComparison, PlanPage, WorkspaceId } from '@orange/sdk';
import { usePointLedger } from '../../api/hooks';
import type { PlanWrites } from '../../api/planHooks';
import { useT } from '../../i18n/useT';
import { deviationText, fieldsText, grouped, itemText, listed, notCounted, progressText, questionText, runsText, saidAbout, spreadText, timeLines, valueText } from '../../lib/plan';
import { ErrorState, Loading, Section, TONE_CLASSES, type Tone } from '../ui';
import { MetricValues } from './MetricValues';
import { PlanFailure, useChange } from './PlanFailure';
import { RunItems } from './RunItems';

const TIME_TONES: Record<NonNullable<PlanComparison['time']>['state'], Tone> = { fit: 'success', no_fit: 'danger', cannot_tell: 'neutral' };
const VERDICTS = ['reached', 'not_reached', 'unclear'] as const;

/** The plan in force beside the imported results. Orange never judges whether the plan was a success. */
export function PlanResults({ ws, view, writes, disabled }: { ws: WorkspaceId; view: PlanPage; writes: PlanWrites; disabled: boolean }) {
  const tr = useT();
  const { t } = tr;
  const runItems = useRef<HTMLDetailsElement>(null);
  const values = useRef<HTMLDetailsElement>(null);
  /** The planned metric whose values are being chosen in the section on all metrics. */
  const [editing, setEditing] = useState<string | null>(null);
  const current = view.current!;
  const found = view.comparison;
  const unsaid = found?.questions.some((q) => q.kind === 'run_not_said' || q.kind === 'dataset_not_said') ?? false;
  // opens for a question and never closes by itself: a choice that is not saved must not go out of sight
  useLayoutEffect(() => {
    if (unsaid && runItems.current) runItems.current.open = true;
  }, [unsaid]);
  const notes = [
    ...(current.file === 'ok' ? [] : [t(`plans.file.${current.file}`, { path: current.path })]),
    ...(view.claim_differs ? [t('plans.note.claim_differs')] : []),
    ...(view.versions.some((v) => v.clock_back) ? [t('plans.note.clock_back')] : []),
    ...(found ? [] : [t('plans.compare.unreadable')]),
  ];
  const warnings = notes.map((text) => (
    <p key={text} className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`}>
      {text}
    </p>
  ));
  if (!found) return <>{warnings}</>;

  const aside = [
    ...(found.set_aside.length
      ? [t('plans.evidence.set_aside', { runs: runsText(tr, found.set_aside.map((r) => (r.why === 'before_plan' ? { run: r.run, why: r.why } : { run: r.run, why: 'set_aside', said: r.why, at: r.at }))) })]
      : []),
    ...(found.not_counted.length ? [t('plans.compare.not_counted', { runs: grouped(tr, found.not_counted.map((r) => ({ run: r.run, why: notCounted(tr, r.reason) }))) })] : []),
  ];
  const openRuns = () => {
    const box = runItems.current;
    if (!box) return;
    box.open = true;
    box.scrollIntoView?.({ block: 'start' });
    (box.querySelector<HTMLElement>('select[data-open]') ?? box.querySelector<HTMLElement>('select'))?.focus();
  };
  const openValues = (metric: string) => {
    if (!values.current) return;
    setEditing(metric);
    values.current.open = true;
    values.current.scrollIntoView?.({ block: 'start' });
    values.current.querySelector('summary')?.focus();
  };

  return (
    <>
      {warnings}
      <Section title={t('web.plan.results.title')}>
        <div className="grid grid-cols-1 gap-4 text-sm">
          <p className="text-base font-medium" data-testid="plan-progress">{found.runs.length === 0 ? t('web.plan.results.none') : progressText(tr, found.got, found.wanted, found.to_run)}</p>
          {found.items.filter((i) => i.without_seed > 0).map((i) => (
            <p key={`${i.kind}-${i.name}-${i.dataset}`}>{t('plans.compare.no_seed', { item: valueText(tr, itemText(tr, i.kind, i.name), i.dataset), n: i.without_seed })}</p>
          ))}
          {found.time && found.runs.length > 0 && (
            <div className={`grid gap-1 rounded-md border px-3 py-2 ${TONE_CLASSES[TIME_TONES[found.time.state]]}`} data-testid="plan-times">
              {timeLines(tr, found.time).map((line) => (
                <p key={line}>{line}</p>
              ))}
            </div>
          )}
          {found.questions.length > 0 && !view.archived && (
            <Block title={t('plans.question.title')} testId="plan-questions">
              {found.questions.map((q) => (
                <li key={`${q.kind}-${q.metric}-${q.datasets.join()}-${q.runs.join()}`} className="grid gap-2">
                  <p>{questionText(tr, q)}</p>
                  {q.kind === 'run_not_said' || q.kind === 'dataset_not_said' ? (
                    !disabled && <div><button type="button" className="btn btn-sm" onClick={openRuns}>{t('web.plan.questions.say_runs')}</button></div>
                  ) : (
                    <>
                      {q.values.length === 0 && <p className="muted">{t(`plans.question.${q.taken ? 'values_taken' : 'no_values'}`)}</p>}
                      <MetricValues key={JSON.stringify(saidAbout(view, q.metric!))} view={view} metric={q.metric!} question={q} found={q.values} writes={writes} disabled={disabled} />
                    </>
                  )}
                </li>
              ))}
            </Block>
          )}
          {found.deviations.length > 0 && (
            <Block title={t('plans.deviation.title')} testId="plan-deviations">
              {found.deviations.map((d) => (
                <li key={JSON.stringify(d)}>
                  {deviationText(tr, d)}
                  {d.kind === 'metric_absent' && !disabled && (
                    <button type="button" className="btn btn-sm mt-1 block" onClick={() => openValues(d.metric!)}>{t('web.plan.values.say', { metric: d.metric })}</button>
                  )}
                </li>
              ))}
            </Block>
          )}
          <Numbers found={found} onSay={disabled || view.archived ? undefined : openValues} />
          {found.got > 0 && (
            <div className="grid gap-2">
              <div>
                <p className="label">{t('plans.field.success')}</p>
                <p className="leading-relaxed whitespace-pre-line [overflow-wrap:anywhere]">{current.plan.success}</p>
              </div>
              <Verdict key={JSON.stringify(view.verdict)} view={view} writes={writes} disabled={disabled} />
            </div>
          )}
          {aside.map((text) => (
            <p key={text} className="muted">{text}</p>
          ))}
        </div>
      </Section>

      {found.runs.length > 0 && (
        <details ref={runItems} className="card min-w-0 p-4 sm:p-5" id="runs" data-testid="plan-runs">
          <summary className="cursor-pointer font-serif text-lg">{t('web.plan.runs.title')}</summary>
          <div className="mt-3"><RunItems ws={ws} view={view} writes={writes} disabled={disabled} /></div>
        </details>
      )}
      {found.runs.length > 0 && <SaidMetrics ws={ws} view={view} writes={writes} disabled={disabled} box={values} editing={editing} setEditing={setEditing} />}
    </>
  );
}

function Block({ title, testId, children }: { title: string; testId: string; children: ReactNode }) {
  return (
    <div data-testid={testId}>
      <h3 className="mb-1 text-base">{title}</h3>
      <ul className="grid gap-3">{children}</ul>
    </div>
  );
}

/** Means of our method and of the baselines, one table per dataset with a column per metric. `onSay`: say which value it is. */
function Numbers({ found, onSay }: { found: PlanComparison; onSay: ((metric: string) => void) | undefined }) {
  const tr = useT();
  const { t, formatNumber } = tr;
  // a column with an open question stays, with the reason below
  const filled = found.numbers.filter((block) => block.open !== null || block.rows.some((r) => r.n > 0));
  if (!filled.length) return null;
  return (
    <div data-testid="plan-numbers">
      <h3 className="mb-1 text-base">{t('plans.compare.numbers')}</h3>
      {[...new Set(filled.map((b) => b.dataset))].map((dataset) => {
        const blocks = filled.filter((b) => b.dataset === dataset);
        return (
          <div key={dataset} className="mb-2 min-w-0">
            <div className="overflow-x-auto">
              <table className="data-table">
                <thead>
                  <tr>
                    <th scope="col" className="normal-case">{dataset}</th>
                    {blocks.map((b) => (
                      <th key={b.metric} scope="col" className="normal-case">{valueText(tr, b.metric, t(`plans.sheet.${b.better}`))}</th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {blocks[0]!.rows.map((row) => (
                    <tr key={`${row.kind}-${row.name}`}>
                      <th scope="row" className="font-normal">{itemText(tr, row.kind, row.name)}</th>
                      {blocks.map((b) => {
                        const cell = b.rows.find((r) => r.kind === row.kind && r.name === row.name);
                        return (
                          <td key={b.metric}>
                            {cell == null || cell.mean === null ? '—' : `${spreadText(tr, cell.mean, cell.std)} (${cell.n})`}
                            {cell != null && cell.difference !== null && row.kind === 'baseline' && (
                              <span className="muted block text-xs">{t('web.plan.numbers.difference', { value: formatNumber(cell.difference, { signDisplay: 'exceptZero', maximumSignificantDigits: 3 }) })}</span>
                            )}
                          </td>
                        );
                      })}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            {blocks.map((b) => {
              const mixed = b.rows.filter((r) => r.looks_percent).map((r) => r.name);
              return (
                <Fragment key={b.metric}>
                  {b.open !== null && (
                    <p className="mt-1" data-testid="plan-numbers-open">
                      {t(`plans.numbers.${b.open}`, { metric: b.metric, dataset, runs: listed(tr, b.open_runs) })}{' '}
                      {b.open === 'dataset_open' && onSay && (
                        <button type="button" className="btn btn-sm" onClick={() => onSay(b.metric)}>{t('web.plan.values.say', { metric: b.metric })}</button>
                      )}
                    </p>
                  )}
                  {mixed.length > 0 && <p className={`mt-1 rounded-md border px-3 py-2 ${TONE_CLASSES.warning}`} data-testid="plan-numbers-percent">{t('plans.numbers.looks_percent', { metric: b.metric, dataset, names: listed(tr, mixed) })}</p>}
                </Fragment>
              );
            })}
          </div>
        );
      })}
      <p className="muted text-xs">{t('web.plan.numbers.hint')}</p>
    </div>
  );
}

/** What the user says about the success criteria; `null` takes it back. */
function Verdict({ view, writes, disabled }: { view: PlanPage; writes: PlanWrites; disabled: boolean }) {
  const { t } = useT();
  const said = view.verdict;
  const [verdict, setVerdict] = useState(said?.verdict ?? null);
  const [note, setNote] = useState(said?.note ?? '');
  const change = useChange();
  const old = said && said.version !== view.versions.length;
  const same = !old && verdict === (said?.verdict ?? null) && note.trim() === (said?.note ?? '');
  const off = disabled || change.busy;
  if (view.archived)
    return said && (
      <p>
        {t('plans.verdict.title')}: {t('plans.verdict.version', { verdict: t(`plans.verdict.${said.verdict}`), version: said.version })}
        {said.note && ` ${said.note}`}
      </p>
    );
  return (
    <fieldset className="grid gap-2" data-testid="plan-verdict">
      <legend className="label">{t('plans.verdict.title')}</legend>
      {old && <p className="muted">{t('web.plan.verdict.old', { verdict: t('plans.verdict.version', { verdict: t(`plans.verdict.${said.verdict}`), version: said.version }) })}</p>}
      <div className="flex flex-wrap gap-x-4 gap-y-1">
        {VERDICTS.map((v) => (
          <label key={v} className="inline-flex items-center gap-2">
            <input type="radio" name="plan-verdict" checked={verdict === v} disabled={off} onChange={() => setVerdict(v)} />
            {t(`plans.verdict.${v}`)}
          </label>
        ))}
      </div>
      <textarea className="input" rows={2} aria-label={t('web.plan.verdict.note')} placeholder={t('web.plan.verdict.note')} value={note} disabled={off} onChange={(e) => setNote(e.target.value)} />
      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn btn-sm" disabled={off || verdict === null || same} onClick={() => void change.run(() => writes.judge({ verdict, note: note.trim() }))}>
          {t('web.plan.verdict.save')}
        </button>
        {said && (
          <button type="button" className="btn btn-sm" disabled={off} onClick={() => void change.run(() => writes.judge({ verdict: null }))}>
            {t('web.plan.verdict.reset')}
          </button>
        )}
      </div>
      <PlanFailure error={change.failure} />
    </fieldset>
  );
}

/** What was said about each planned metric, and where to change it: a value may also be missing without a question. */
function SaidMetrics({
  ws,
  view,
  writes,
  disabled,
  box,
  editing,
  setEditing,
}: {
  ws: WorkspaceId;
  view: PlanPage;
  writes: PlanWrites;
  disabled: boolean;
  box: RefObject<HTMLDetailsElement | null>;
  editing: string | null;
  setEditing: (metric: string | null) => void;
}) {
  const tr = useT();
  const { t } = tr;
  const ledger = usePointLedger(ws, view.point_id, editing !== null);
  const linked = useLocation().hash === '#values';
  useEffect(() => {
    if (linked) box.current?.scrollIntoView?.({ block: 'start' });
  }, [linked, box]);
  return (
    <details ref={box} open={linked} className="card min-w-0 p-4 sm:p-5" id="values" data-testid="plan-values">
      <summary className="cursor-pointer font-serif text-lg">{t('web.plan.values.title')}</summary>
      <dl className="mt-3 grid gap-3 text-sm">
        {view.current!.plan.metrics.map(({ name }) => {
          const said = saidAbout(view, name)?.values;
          const named = Array.isArray(said) ? listed(tr, said.map((v) => valueText(tr, v.name, v.split, v.dataset))) : '';
          const byName = view.comparison?.numbers.some((b) => b.metric === name && b.by_name);
          const text = said === undefined ? t('web.plan.values.by_name') : named === '' ? t('web.plan.values.said_none') : byName ? t('plans.values.also_by_name', { values: named }) : named;
          return (
            <Fragment key={name}>
              <dt className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{name}</span>
                <span className="muted">{text}</span>
                {!view.archived && (
                  <button type="button" className="btn btn-sm" aria-expanded={editing === name} aria-label={t('web.plan.values.say', { metric: name })} disabled={disabled} onClick={() => setEditing(editing === name ? null : name)}>
                    {t('web.plan.values.change')}
                  </button>
                )}
              </dt>
              {editing === name && (
                <dd>
                  {ledger.isError ? (
                    <ErrorState error={ledger.error} />
                  ) : !ledger.data ? (
                    <Loading />
                  ) : (
                    <MetricValues key={JSON.stringify(said)} view={view} metric={name} found={ledger.data.items.map((e) => ({ name: e.name, split: e.split ?? null }))} writes={writes} disabled={disabled} onSaved={() => setEditing(null)} />
                  )}
                </dd>
              )}
            </Fragment>
          );
        })}
      </dl>
    </details>
  );
}

/** Every version with its reason and what it changed. */
export function PlanVersions({ view, base }: { view: PlanPage; base: string }) {
  const tr = useT();
  const { t, formatDate } = tr;
  return (
    <details className="card min-w-0 p-4 sm:p-5" data-testid="plan-versions">
      <summary className="cursor-pointer font-serif text-lg">{t('web.plan.versions.title')}</summary>
      <ul className="mt-3 grid gap-3 text-sm">
        {[...view.versions].reverse().map((v) => (
          <li key={v.version}>
            <p>
              <Link to={`${base}?version=${v.version}`}>{t('web.plan.versions.line', { version: v.version, time: formatDate(v.locked_at) })}</Link>
            </p>
            {v.changed.length > 0 && <p>{t('web.plan.versions.changed', { fields: fieldsText(tr, v.changed) })}</p>}
            {v.reason && <p className="muted whitespace-pre-line [overflow-wrap:anywhere]">{t('web.plan.versions.reason', { reason: v.reason })}</p>}
          </li>
        ))}
      </ul>
    </details>
  );
}
