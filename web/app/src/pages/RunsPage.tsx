import { useEffect, useMemo, useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router';
import { useQueries } from '@tanstack/react-query';
import { isApiError, type RunMark, type RunSummary } from '@orange/sdk';
import { useComputeBackends, usePoints } from '../api/hooks';
import { useExperiments, useImportRun, useLedgerInfinite, useMarkRun, useRunsFiltered } from '../api/runsHooks';
import { useReadOnly } from '../api/useReadOnly';
import { qk } from '../api/keys';
import { useClient } from '../services';
import { CurvesOverlay } from '../components/RunCurves';
import { dataWarningText } from '../components/DatasetsPanel';
import { Badge, Dialog, EmptyState, ErrorState, Field, Loading, PageHeader, Section, TONE_CLASSES, useErrorText } from '../components/ui';
import { useToast } from '../components/Toasts';
import { useT, type Translator } from '../i18n/useT';
import { costParts, durationParts, durationSeconds, metricUnion, seedsLabel } from '../lib/runs';
import { usePageTitle } from '../lib/usePageTitle';

const MARKS = ['for_paper', 'none', 'void'] as const;
const STATUSES = ['succeeded', 'failed', 'cancelled', 'unknown'] as const;
const MAX_COMPARE = 8;

/** "Data & figures" shows datasets/figures/tables; this page is experiments, runs and the ledger. */
export function RunsPage() {
  const { ws = '' } = useParams();
  const { t } = useT();
  const [params, setParams] = useSearchParams();
  const experiment = params.get('experiment') ?? '';
  const point = params.get('point') ?? '';
  const mark = params.get('mark') ?? '';
  const status = params.get('status') ?? '';
  usePageTitle(t('web.runs.title'), ws);

  const runsQuery = useRunsFiltered(ws, { experiment: experiment || undefined, point: point || undefined, mark: mark || undefined });
  const experiments = useExperiments(ws);
  const points = usePoints(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const [ticked, setTicked] = useState<string[]>([]);
  const [voiding, setVoiding] = useState<RunSummary | null>(null);
  const [importing, setImporting] = useState(false);

  const setFilter = (key: string, value: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(key, value);
    else next.delete(key);
    setParams(next, { replace: true });
  };

  const runs = useMemo(() => (runsQuery.data ?? []).filter((r) => !status || r.status === status), [runsQuery.data, status]);
  const pointOptions = useMemo(() => [...new Set((runsQuery.data ?? []).map((r) => r.point_id).filter((x): x is string => Boolean(x)))].sort(), [runsQuery.data]);
  const base = `/w/${encodeURIComponent(ws)}`;
  const hasFilters = Boolean(experiment || point || mark || status);

  // hidden ticks do not count towards the cap and never leave a ComparePanel with zero chosen runs
  const visibleIds = useMemo(() => new Set(runs.map((r) => r.id)), [runs]);
  useEffect(() => {
    setTicked((prev) => {
      const next = prev.filter((id) => visibleIds.has(id));
      return next.length === prev.length ? prev : next;
    });
  }, [visibleIds]);

  const toggle = (id: string, on: boolean) =>
    setTicked((prev) => (on ? [...prev, id] : prev.filter((x) => x !== id)));
  const clearFilters = () => setParams(new URLSearchParams(), { replace: true });

  return (
    <>
      <PageHeader
        title={t('web.runs.title')}
        subtitle={
          <>
            {t('web.runs.subtitle')} <Link to={`${base}/results`}>{t('web.runs.link_results')}</Link>
          </>
        }
        actions={
          <button type="button" className="btn btn-primary" onClick={() => setImporting(true)} disabled={readOnly} title={readOnly ? hint : undefined}>
            {t('web.runs.import_button')}
          </button>
        }
      />
      <div className="grid grid-cols-1 gap-5">
        <Section title={t('web.runs.list_title')} id="runs-list">
          <div className="mb-4 grid grid-cols-1 gap-3 text-sm sm:grid-cols-2 lg:grid-cols-4">
            <FilterSelect label={t('web.runs.filter.experiment')} value={experiment} onChange={(v) => setFilter('experiment', v)} allLabel={t('web.runs.filter.all_experiments')}>
              {(experiments.data ?? []).map((e) => (
                <option key={e.id} value={e.id}>{t('web.runs.filter.experiment_option', { id: e.id, title: e.title, count: e.runs })}</option>
              ))}
            </FilterSelect>
            <FilterSelect label={t('web.runs.filter.point')} value={point} onChange={(v) => setFilter('point', v)} allLabel={t('web.runs.filter.all_points')}>
              {pointOptions.map((p) => (
                <option key={p} value={p}>{p}{points.data?.find((x) => x.id === p)?.title ? ` · ${points.data.find((x) => x.id === p)!.title}` : ''}</option>
              ))}
            </FilterSelect>
            <FilterSelect label={t('web.runs.filter.mark')} value={mark} onChange={(v) => setFilter('mark', v)} allLabel={t('web.runs.filter.all_marks')}>
              {MARKS.map((m) => (
                <option key={m} value={m}>{t(`web.runs.mark.${m}`)}</option>
              ))}
            </FilterSelect>
            <FilterSelect label={t('web.runs.filter.status')} value={status} onChange={(v) => setFilter('status', v)} allLabel={t('web.runs.filter.all_statuses')}>
              {STATUSES.map((s) => (
                <option key={s} value={s}>{t(`compute.run_status.${s}`)}</option>
              ))}
            </FilterSelect>
          </div>
          {runsQuery.isPending ? (
            <Loading />
          ) : runsQuery.isError ? (
            <ErrorState error={runsQuery.error} onRetry={() => void runsQuery.refetch()} />
          ) : runs.length === 0 ? (
            hasFilters ? (
              <EmptyState>
                {t('web.runs.empty_filtered')}{' '}
                <button type="button" className="btn btn-sm" onClick={clearFilters}>{t('web.runs.clear_filters')}</button>
              </EmptyState>
            ) : (
              <EmptyState>{t('web.runs.empty')}</EmptyState>
            )
          ) : (
            <RunsTable ws={ws} runs={runs} ticked={ticked} onToggle={toggle} onVoid={setVoiding} />
          )}
        </Section>

        {ticked.length > 0 && <ComparePanel ws={ws} runs={runs} ticked={ticked} />}

        <ExperimentsList ws={ws} onPick={(id) => setFilter('experiment', id)} />

        <LedgerSection ws={ws} experiment={experiment} point={point} mark={mark} />
      </div>
      {voiding && <VoidDialog ws={ws} run={voiding} onClose={() => setVoiding(null)} />}
      {importing && <ImportDialog ws={ws} onClose={() => setImporting(false)} />}
    </>
  );
}

function FilterSelect({ label, value, onChange, allLabel, children }: { label: string; value: string; onChange: (v: string) => void; allLabel: string; children: React.ReactNode }) {
  return (
    <label className="flex min-w-0 flex-col gap-1">
      <span className="label">{label}</span>
      <select className="input" value={value} onChange={(e) => onChange(e.target.value)}>
        <option value="">{allLabel}</option>
        {children}
      </select>
    </label>
  );
}

function RunsTable({ ws, runs, ticked, onToggle, onVoid }: { ws: string; runs: RunSummary[]; ticked: string[]; onToggle: (id: string, on: boolean) => void; onVoid: (r: RunSummary) => void }) {
  const { t, label, formatDate, formatNumber } = useT();
  const mark = useMarkRun(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const base = `/w/${encodeURIComponent(ws)}`;
  const maxed = ticked.length >= MAX_COMPARE;

  const act = (run: RunSummary, body: { mark: 'for_paper' | 'none'; reason?: string }, doneKey: string) => {
    if (readOnly) return;
    mark.mutate(
      { rid: run.id, body: { ...body, revision: run.revision } },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t(doneKey, { id: run.id }) }),
        onError: (err) => {
          if (isApiError(err) && err.status === 409 && err.code === 'conflict') toast.push({ kind: 'error', message: t('web.runs.conflict') });
          else toast.push({ kind: 'error', message: errorText(err) });
        },
      },
    );
  };

  return (
    <div className="orange-scrollbar overflow-x-auto">
      <table className="data-table data-table-compact">
        <caption className="sr-only">{t('web.runs.title')}</caption>
        <thead>
          <tr>
            <th scope="col">{t('web.runs.col.compare')}</th>
            <th scope="col">{t('web.runs.col.id')}</th>
            <th scope="col">{t('web.runs.col.experiment')}</th>
            <th scope="col">{t('web.runs.col.point')}</th>
            <th scope="col">{t('web.runs.col.status')}</th>
            <th scope="col">{t('web.runs.col.mark')}</th>
            <th scope="col">{t('web.runs.col.metrics')}</th>
            <th scope="col">{t('web.runs.col.seeds')}</th>
            <th scope="col">{t('web.runs.col.duration')}</th>
            <th scope="col">{t('web.runs.col.cost')}</th>
            <th scope="col">{t('web.runs.col.provenance')}</th>
            <th scope="col">{t('web.runs.col.imported')}</th>
            <th scope="col"><span className="sr-only">{t('web.runs.col.mark')}</span></th>
          </tr>
        </thead>
        <tbody>
          {runs.map((r) => {
            const checked = ticked.includes(r.id);
            const metrics = Object.entries(r.metrics ?? {});
            const dur = durationParts(durationSeconds(r.started_at, r.ended_at));
            const cost = costParts(r.cost);
            return (
              <tr key={r.id} data-testid={`run-row-${r.id}`}>
                <td>
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={!checked && maxed}
                    onChange={(e) => onToggle(r.id, e.target.checked)}
                    aria-label={t('web.runs.compare_aria', { id: r.id })}
                    title={!checked && maxed ? t('web.runs.compare_max') : undefined}
                  />
                </td>
                <td className="font-mono text-xs whitespace-nowrap">
                  <Link to={`${base}/runs/${encodeURIComponent(r.id)}`} className={r.citable ? '' : 'line-through'}>{r.id}</Link>
                </td>
                <td className="font-mono text-xs">{r.experiment_id}</td>
                <td className="font-mono text-xs">{r.point_id ? <Link to={`${base}/points/${encodeURIComponent(r.point_id)}`}>{r.point_id}</Link> : '—'}</td>
                <td><Badge tone={r.status === 'succeeded' ? 'success' : r.status === 'failed' ? 'danger' : 'neutral'}>{label(`compute.run_status.${r.status}`)}</Badge></td>
                <td>
                  {r.mark === 'for_paper' && <Badge tone="accent">{label('compute.mark.for_paper')}</Badge>}
                  {r.mark === 'void' && <Badge tone="danger" title={r.mark_reason ?? undefined}>{label('compute.mark.void')}</Badge>}
                  {r.mark === 'none' && <span className="muted">—</span>}
                  {r.mark === 'void' && r.mark_reason && <span className="muted block text-xs line-through">{r.mark_reason}</span>}
                </td>
                <td className="font-mono text-xs">
                  {metrics.slice(0, 3).map(([k, v]) => `${k}=${formatNumber(v, { maximumSignificantDigits: 4 })}`).join(' · ')}
                  {metrics.length > 3 && <span className="muted"> {t('web.runs.more_metrics', { n: metrics.length - 3 })}</span>}
                  {metrics.length === 0 && '—'}
                </td>
                <td className="font-mono text-xs">{seedsLabel(r.seeds) ?? '—'}</td>
                <td className="text-xs whitespace-nowrap">{dur ? t(`web.runs.duration.${dur.key}`, dur) : '—'}</td>
                <td className="text-xs whitespace-nowrap" data-testid={`cost-${r.id}`}>
                  {cost.amount != null && cost.gpuHours != null
                    ? t('web.runs.cost.gpu_hours', { amount: formatNumber(cost.amount), currency: cost.currency ?? '', hours: formatNumber(cost.gpuHours) })
                    : cost.amount != null
                      ? t('web.runs.cost.amount_only', { amount: formatNumber(cost.amount), currency: cost.currency ?? '' })
                      : cost.gpuHours != null
                        ? t('web.runs.cost.gpu_only', { hours: formatNumber(cost.gpuHours) })
                        : '—'}
                </td>
                <td>
                  <Badge tone={r.provenance === 'complete' ? 'success' : 'warning'} title={r.provenance === 'partial' ? r.missing_provenance.map((f) => label(`compute.provenance.field.${f}`)).join(', ') : undefined}>
                    {label(`compute.provenance.${r.provenance}`)}
                    {r.provenance === 'partial' && r.missing_provenance.length > 0 && (
                      <span className="sr-only">: {r.missing_provenance.map((f) => label(`compute.provenance.field.${f}`)).join(', ')}</span>
                    )}
                  </Badge>
                </td>
                <td className="muted text-xs">{r.imported_at ? formatDate(r.imported_at) : '—'}</td>
                <td>
                  <div className="flex flex-wrap gap-1">
                    {r.mark !== 'for_paper' && r.mark !== 'void' && (
                      <button type="button" className="btn btn-sm whitespace-nowrap" disabled={mark.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => act(r, { mark: 'for_paper' }, 'web.runs.marked_toast')} aria-label={t('web.runs.action.mark_aria', { id: r.id })}>
                        {t('web.runs.action.mark_for_paper')}
                      </button>
                    )}
                    {r.mark === 'for_paper' && (
                      <button type="button" className="btn btn-sm whitespace-nowrap" disabled={mark.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => act(r, { mark: 'none' }, 'web.runs.unmarked_toast')} aria-label={t('web.runs.action.unmark_aria', { id: r.id })}>
                        {t('web.runs.action.remove_mark')}
                      </button>
                    )}
                    {r.mark !== 'void' && (
                      <button type="button" className="btn btn-sm btn-ghost whitespace-nowrap" disabled={mark.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => onVoid(r)} aria-label={t('web.runs.action.void_aria', { id: r.id })}>
                        {t('web.runs.action.void')}
                      </button>
                    )}
                  </div>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

function ComparePanel({ ws, runs, ticked }: { ws: string; runs: RunSummary[]; ticked: string[] }) {
  const { t, formatNumber } = useT();
  const client = useClient();
  const chosen = runs.filter((r) => ticked.includes(r.id));
  const rows = metricUnion(chosen);
  const curves = useQueries({
    queries: chosen.map((r) => ({ queryKey: qk.runCurves(ws, r.id), queryFn: () => client.getRunCurves(ws, r.id) })),
  });
  const entries = chosen.map((r, i) => ({ runId: r.id, curves: curves[i]?.data, isPending: curves[i]?.isPending, isError: curves[i]?.isError, error: curves[i]?.error, refetch: curves[i]?.refetch }));
  return (
    <Section title={t('web.runs.compare_title')} id="runs-compare">
      <p className="muted mb-3 text-xs">{t('web.runs.compare_hint')}</p>
      {chosen.length < 2 && <p className="muted mb-3 text-xs" data-testid="compare-pick">{t('web.runs.compare_pick')}</p>}
      {chosen.length >= MAX_COMPARE && <p className="muted mb-3 text-xs" data-testid="compare-max">{t('web.runs.compare_max')}</p>}
      {chosen.length >= 2 && (
        <div className="mb-4 overflow-x-auto">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">{t('web.runs.compare.col.metric')}</th>
                {chosen.map((r) => (
                  <th key={r.id} scope="col" className="font-mono">{r.id}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rows.map((m) => (
                <tr key={m}>
                  <td className="font-mono text-xs">{m}</td>
                  {chosen.map((r) => (
                    <td key={r.id} className="font-mono text-xs">{m in (r.metrics ?? {}) ? formatNumber(r.metrics[m]!, { maximumSignificantDigits: 4 }) : t('web.runs.compare_missing')}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <h3 className="label mb-2">{t('web.runs.curves_title')}</h3>
      <CurvesOverlay entries={entries} />
    </Section>
  );
}

function ExperimentsList({ ws, onPick }: { ws: string; onPick: (id: string) => void }) {
  const { t, formatDate } = useT();
  const experiments = useExperiments(ws);
  return (
    <Section title={t('web.runs.experiments_title')} id="runs-experiments">
      {experiments.isPending ? (
        <Loading />
      ) : experiments.isError ? (
        <ErrorState error={experiments.error} onRetry={() => void experiments.refetch()} />
      ) : (experiments.data ?? []).length === 0 ? (
        <EmptyState>{t('web.runs.experiments.empty')}</EmptyState>
      ) : (
        <div className="overflow-x-auto">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">{t('web.runs.experiments.col.id')}</th>
                <th scope="col">{t('web.runs.experiments.col.title')}</th>
                <th scope="col">{t('web.runs.experiments.col.point')}</th>
                <th scope="col">{t('web.runs.experiments.col.runs')}</th>
                <th scope="col">{t('web.runs.experiments.col.created')}</th>
              </tr>
            </thead>
            <tbody>
              {(experiments.data ?? []).map((e) => (
                <tr key={e.id} data-testid={`experiment-row-${e.id}`}>
                  <td className="font-mono text-xs">
                    <button type="button" className="font-mono text-accent-700 underline dark:text-accent-200" onClick={() => onPick(e.id)} aria-label={t('web.runs.experiments.open_aria', { id: e.id })}>{e.id}</button>
                  </td>
                  <td>{e.title}</td>
                  <td className="font-mono text-xs">{e.point_id ?? '—'}</td>
                  <td>{e.runs}</td>
                  <td className="muted text-xs">{e.created_at ? formatDate(e.created_at) : '—'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

function LedgerSection({ ws, experiment, point, mark }: { ws: string; experiment: string; point: string; mark: string }) {
  const { t, formatNumber } = useT();
  const [metric, setMetric] = useState('');
  const [opened, setOpened] = useState(false);
  const ledger = useLedgerInfinite(
    ws,
    { experiment: experiment || undefined, point: point || undefined, metric: metric || undefined, mark: (mark || undefined) as RunMark | undefined },
    opened,
  );
  const items = (ledger.data?.pages ?? []).flatMap((p) => p.items);
  const base = `/w/${encodeURIComponent(ws)}`;
  return (
    <details className="card min-w-0 p-4 sm:p-5" id="runs-ledger" onToggle={(e) => setOpened((e.currentTarget as HTMLDetailsElement).open)}>
      <summary className="cursor-pointer text-lg font-semibold">{t('web.runs.ledger_title')}</summary>
      <p className="muted mt-2 text-xs">{t('web.runs.ledger_hint')}</p>
      <label className="mt-3 inline-flex flex-col gap-1 text-sm">
        <span className="label">{t('web.runs.ledger.metric')}</span>
        <input className="input w-auto" value={metric} onChange={(e) => setMetric(e.target.value)} placeholder={t('web.runs.ledger.metric_placeholder')} />
      </label>
      {ledger.isPending ? (
        <Loading />
      ) : ledger.isError ? (
        <ErrorState error={ledger.error} onRetry={() => void ledger.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState>{t('web.runs.ledger.empty')}</EmptyState>
      ) : (
        <div className="orange-scrollbar mt-3 overflow-x-auto">
          <table className="data-table min-w-[880px]">
            <thead>
              <tr>
                <th scope="col">{t('web.runs.ledger.col.entry')}</th>
                <th scope="col">{t('web.runs.ledger.col.run')}</th>
                <th scope="col">{t('web.runs.ledger.col.metric')}</th>
                <th scope="col">{t('web.runs.ledger.col.value')}</th>
                <th scope="col">{t('web.runs.ledger.col.unit')}</th>
                <th scope="col">{t('web.runs.ledger.col.split')}</th>
                <th scope="col">{t('web.runs.ledger.col.seed')}</th>
                <th scope="col">{t('web.runs.ledger.col.step')}</th>
                <th scope="col">{t('web.runs.ledger.col.source')}</th>
                <th scope="col">{t('web.runs.ledger.col.citable')}</th>
              </tr>
            </thead>
            <tbody>
              {items.map((e) => (
                <tr key={e.id} data-testid={`ledger-row-${e.id}`}>
                  <td className="font-mono text-xs">{e.id}</td>
                  <td className="font-mono text-xs"><Link to={`${base}/runs/${encodeURIComponent(e.run_id)}`}>{e.run_id}</Link></td>
                  <td className="font-mono text-xs">{e.name}</td>
                  <td className="font-mono text-xs">{formatNumber(e.value, { maximumSignificantDigits: 6 })}</td>
                  <td className="text-xs">{e.unit ?? '—'}</td>
                  <td className="text-xs">{e.split ?? '—'}</td>
                  <td className="font-mono text-xs">{e.seed ?? '—'}</td>
                  <td className="font-mono text-xs">{e.step ?? '—'}</td>
                  <td className="font-mono text-xs">{e.source.file}{e.source.line != null ? `:${e.source.line}` : ''}</td>
                  <td className="text-xs">{e.citable ? t('web.runs.ledger.citable_yes') : t('web.runs.ledger.citable_no')}</td>
                </tr>
              ))}
            </tbody>
          </table>
          {ledger.hasNextPage && (
            <button type="button" className="btn btn-sm mt-3" onClick={() => void ledger.fetchNextPage()} disabled={ledger.isFetchingNextPage}>
              {t('web.runs.ledger.show_more')}
            </button>
          )}
        </div>
      )}
    </details>
  );
}

function VoidDialog({ ws, run, onClose }: { ws: string; run: RunSummary; onClose: () => void }) {
  const { t } = useT();
  const mark = useMarkRun(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [reason, setReason] = useState('');
  const submit = () => {
    if (readOnly || !reason.trim()) return;
    mark.mutate(
      { rid: run.id, body: { mark: 'void', reason: reason.trim(), revision: run.revision } },
      {
        onSuccess: () => {
          toast.push({ kind: 'success', message: t('web.runs.voided_toast', { id: run.id }) });
          onClose();
        },
        onError: (err) => {
          if (isApiError(err) && err.status === 409 && err.code === 'conflict') toast.push({ kind: 'error', message: t('web.runs.conflict') });
          else toast.push({ kind: 'error', message: errorText(err) });
        },
      },
    );
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.runs.void.title', { id: run.id })}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>{t('common.cancel')}</button>
          <button type="button" className="btn btn-danger" disabled={!reason.trim() || mark.isPending || readOnly} title={readOnly ? hint : undefined} onClick={submit} aria-busy={mark.isPending}>
            {t('web.runs.void.confirm')}
          </button>
        </>
      }
    >
      <p className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`}>{t('web.runs.void.body')}</p>
      <Field label={t('web.runs.void.reason')} htmlFor="void-reason">
        <textarea id="void-reason" className="input" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={2000} rows={3} required />
      </Field>
    </Dialog>
  );
}

function ImportDialog({ ws, onClose }: { ws: string; onClose: () => void }) {
  const tr = useT();
  const { t } = tr;
  const navigate = useNavigate();
  const experiments = useExperiments(ws);
  const points = usePoints(ws);
  const backends = useComputeBackends(ws);
  const importRun = useImportRun(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [result, setResult] = useState<{ id: string; warnings: string[] } | null>(null);
  const [path, setPath] = useState('');
  const [experiment, setExperiment] = useState('');
  const [title, setTitle] = useState('');
  const [point, setPoint] = useState('');
  const [backend, setBackend] = useState('local');
  const [labels, setLabels] = useState('');
  const [forPaper, setForPaper] = useState(false);
  const [duplicate, setDuplicate] = useState<{ run: string } | null>(null);
  const base = `/w/${encodeURIComponent(ws)}`;

  const parseLabels = () =>
    Object.fromEntries(
      labels.split('\n').map((l) => l.trim()).filter(Boolean).map((l) => {
        const i = l.indexOf('=');
        return i < 0 ? [l, ''] : [l.slice(0, i).trim(), l.slice(i + 1).trim()];
      }),
    );

  const submit = (allowDuplicate: boolean) => {
    if (readOnly || !path.trim()) return;
    importRun.mutate(
      {
        path: path.trim(),
        experiment: experiment || undefined,
        title: experiment ? undefined : title.trim() || undefined,
        point: point || undefined,
        backend: backend || undefined,
        labels: parseLabels(),
        mark: forPaper ? 'for_paper' : undefined,
        allow_duplicate: allowDuplicate,
      },
      {
        onSuccess: (res) => {
          if (res.warnings.length === 0) {
            toast.push({ kind: 'success', message: t('web.runs.import.done', { id: res.run.id }) });
            onClose();
            navigate(`${base}/runs/${encodeURIComponent(res.run.id)}`);
          } else {
            // keep the dialog open in a result step so the warnings are not lost
            setResult({ id: res.run.id, warnings: res.warnings });
          }
        },
        onError: (err) => {
          if (isApiError(err) && err.code === 'run.already_imported') {
            setDuplicate({ run: String(err.details.run ?? '') });
          } else {
            toast.push({ kind: 'error', message: errorText(err) });
          }
        },
      },
    );
  };

  const openRun = (id: string) => {
    onClose();
    navigate(`${base}/runs/${encodeURIComponent(id)}`);
  };

  if (result) {
    return (
      <Dialog
        open
        onClose={onClose}
        title={t('web.runs.import.title')}
        footer={
          <>
            <button type="button" className="btn" onClick={onClose}>{t('common.close')}</button>
            <button type="button" className="btn btn-primary" onClick={() => openRun(result.id)} data-testid="import-open-run">
              {t('web.runs.import.open_run', { id: result.id })}
            </button>
          </>
        }
      >
        <p className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.success}`} data-testid="import-done">
          {t('web.runs.import.done', { id: result.id })}
        </p>
        <div data-testid="import-warnings">
          <p className="label">{t('web.runs.import.warnings')}</p>
          <ul className="muted grid gap-0.5 text-xs">
            {result.warnings.map((w) => (
              <li key={w}>{warningText(w, tr)}</li>
            ))}
          </ul>
        </div>
      </Dialog>
    );
  }

  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.runs.import.title')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>{t('common.cancel')}</button>
          <button type="button" className="btn btn-primary" disabled={!path.trim() || importRun.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => submit(false)} aria-busy={importRun.isPending}>
            {t('web.runs.import.submit')}
          </button>
        </>
      }
    >
      <p className="mb-3 text-sm">{t('web.runs.import.intro')}</p>
      <Field label={t('web.runs.import.path')} htmlFor="import-path">
        <input id="import-path" className="input font-mono" value={path} onChange={(e) => setPath(e.target.value)} placeholder={t('web.runs.import.path_placeholder')} />
      </Field>
      <Field label={t('web.runs.import.experiment')} htmlFor="import-experiment">
        <select id="import-experiment" className="input" value={experiment} onChange={(e) => setExperiment(e.target.value)}>
          <option value="">{t('web.runs.import.new_experiment')}</option>
          {(experiments.data ?? []).map((e) => (
            <option key={e.id} value={e.id}>{e.id} · {e.title}</option>
          ))}
        </select>
      </Field>
      {!experiment && (
        <Field label={t('web.runs.import.title_label')} htmlFor="import-title">
          <input id="import-title" className="input" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={300} />
        </Field>
      )}
      <Field label={t('web.runs.import.point')} htmlFor="import-point">
        <select id="import-point" className="input" value={point} onChange={(e) => setPoint(e.target.value)}>
          <option value="">{t('web.runs.import.no_point')}</option>
          {(points.data ?? []).map((p) => (
            <option key={p.id} value={p.id}>{p.id} · {p.title}</option>
          ))}
        </select>
      </Field>
      <Field label={t('web.runs.import.backend')} htmlFor="import-backend">
        <select id="import-backend" className="input" value={backend} onChange={(e) => setBackend(e.target.value)}>
          <option value="local">{t('web.runs.import.backend_local')}</option>
          {(backends.data?.items ?? []).filter((b) => b.id !== 'local').map((b) => (
            <option key={b.id} value={b.id}>{b.label ?? b.id}</option>
          ))}
        </select>
      </Field>
      <Field label={t('web.runs.import.labels')} htmlFor="import-labels">
        <textarea id="import-labels" className="input font-mono" value={labels} onChange={(e) => setLabels(e.target.value)} rows={2} placeholder="rank=8" />
      </Field>
      <label className="inline-flex items-center gap-2 text-sm">
        <input type="checkbox" checked={forPaper} onChange={(e) => setForPaper(e.target.checked)} />
        {t('web.runs.import.mark')}
      </label>
      {duplicate && (
        <div className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="import-duplicate">
          <p>{t('web.runs.import.already_imported', { run: duplicate.run })}</p>
          <div className="mt-2 flex gap-2">
            <Link className="btn btn-sm" to={`${base}/runs/${encodeURIComponent(duplicate.run)}`}>{t('web.runs.import.open_existing', { run: duplicate.run })}</Link>
            <button type="button" className="btn btn-sm" disabled={importRun.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => submit(true)}>
              {t('web.runs.import.second_copy')}
            </button>
          </div>
        </div>
      )}
    </Dialog>
  );
}

function warningText(w: string, tr: Translator): string {
  const { t, label } = tr;
  if (w === 'provenance_partial') return t('web.runs.import.warning.provenance_partial');
  if (w === 'data_manifest_differs') return t('web.runs.import.warning.data_manifest_differs');
  if (w === 'time_without_zone') return t('web.runs.import.warning.time_without_zone');
  if (w === 'start_without_time') return t('web.runs.import.warning.start_without_time');
  if (w === 'start_after_import') return t('web.runs.import.warning.start_after_import');
  if (w === 'start_too_early') return t('web.runs.import.warning.start_too_early');
  if (w === 'no_run_json') return t('web.runs.import.warning.no_run_json');
  if (w === 'hardware_keys_dropped') return t('web.runs.import.warning.hardware_keys_dropped');
  if (w === 'extra_dropped') return t('web.runs.import.warning.extra_dropped');
  if (w === 'labels_truncated') return t('web.runs.import.warning.labels_truncated');
  if (w === 'notes_truncated') return t('web.runs.import.warning.notes_truncated');
  if (w === 'metrics_json_unreadable') return t('web.runs.import.warning.metrics_json_unreadable');
  if (w === 'metrics_truncated') return t('web.runs.import.warning.metrics_truncated');
  if (w === 'run_json_unreadable') return t('web.runs.import.warning.run_json_unreadable');
  if (w === 'run_json_not_object') return t('web.runs.import.warning.run_json_not_object');
  if (w.startsWith('metrics_skipped:')) return t('web.runs.import.warning.metrics_skipped', { count: w.slice('metrics_skipped:'.length) });
  if (w.startsWith('duplicate_of:')) return t('web.runs.import.warning.duplicate_of', { run: w.slice('duplicate_of:'.length) });
  if (w.startsWith('renamed:')) return t('web.runs.import.warning.renamed', { path: w.slice('renamed:'.length) });
  if (w.startsWith('env_lock_detected:')) return t('web.runs.import.warning.env_lock_detected', { path: w.slice('env_lock_detected:'.length) });
  if (w.startsWith('invalid_field:')) return label(`compute.provenance.field.${w.slice('invalid_field:'.length)}`);
  // symlink_skipped / dir_skipped / special_file_skipped / unsafe_name_skipped: the data catalog's helper
  const dataWarning = dataWarningText(tr, w);
  if (dataWarning !== w) return dataWarning;
  return t('web.runs.import.warning.other', { code: w });
}
