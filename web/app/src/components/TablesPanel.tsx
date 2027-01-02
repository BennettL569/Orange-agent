import { useId, useState, type FormEvent } from 'react';
import type { TableInfo, TableStatus, WorkspaceId } from '@orange/sdk';
import { usePapers, useRuns } from '../api/hooks';
import { useCreateTable, useTable, useTables } from '../api/resultsHooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { formatBytes } from '../lib/bytes';
import { MetricPicker, RESULT_NAME_RE, resultWarningText } from './FiguresPanel';
import { RunPicker, RunRefs, citableRuns, useMetricNames } from './RunPicker';
import { Badge, EmptyState, ErrorState, Field, Loading, Section, TONE_CLASSES, useErrorText, type Tone } from './ui';

/** Limits of `POST …/tables` (orange_core.results.tables). */
const MAX_TABLE_METRICS = 12;
const MAX_TABLE_RUNS = 40;

const TABLE_TONE: Record<TableStatus, Tone> = { ok: 'success', missing: 'warning', mismatch: 'danger', invalid: 'danger' };

/** Tables of `results/tables/`: every cell is `\ov{…}` of one ledger entry, so a paper can `\input` them. */
export function TablesPanel({ ws }: { ws: WorkspaceId }) {
  const { t } = useT();
  const tables = useTables(ws);
  const items = tables.data ?? [];
  return (
    <Section title={t('web.results.tables.title')} id="tables">
      <p className="muted mb-3 text-xs">{t('web.results.tables.intro')}</p>
      <TableForm ws={ws} />
      {tables.isPending ? (
        <Loading />
      ) : tables.isError ? (
        <ErrorState error={tables.error} onRetry={() => void tables.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState>{t('web.results.tables.empty')}</EmptyState>
      ) : (
        <ul className="grid gap-3" aria-label={t('web.results.tables.list')}>
          {items.map((tb) => (
            <TableItem key={tb.name} ws={ws} table={tb} />
          ))}
        </ul>
      )}
    </Section>
  );
}

function TableItem({ ws, table: tb }: { ws: WorkspaceId; table: TableInfo }) {
  const tr = useT();
  const { t } = tr;
  const [open, setOpen] = useState(false);
  const detailId = useId();
  const detail = useTable(ws, tb.name, open);
  const spec = tb.provenance?.spec;
  const metrics = Array.isArray(spec?.metrics) ? spec.metrics : [];
  return (
    <li className="rounded-md border border-stone-200 p-3 dark:border-stone-700/80" data-testid={`table-${tb.name}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="font-mono text-sm font-medium">{tb.name}</span>
        <Badge tone={TABLE_TONE[tb.status]}>{t(`web.results.table.status.${tb.status}`)}</Badge>
        {tb.csv && <Badge>CSV</Badge>}
        <button type="button" className="btn btn-sm ml-auto" aria-expanded={open} aria-controls={detailId} onClick={() => setOpen((v) => !v)}>
          {open ? t('web.results.table.hide_source') : t('web.results.table.show_source')}
        </button>
      </div>
      <p className="muted mt-1 font-mono text-xs">
        {tb.path} · {formatBytes(tr, tb.bytes)}
      </p>
      <p className="mt-1 text-sm">
        <span className="muted text-xs">{t('web.results.table.metrics')}</span> <span className="font-mono text-xs">{metrics.join(', ') || '—'}</span>
      </p>
      <p className="mt-1 text-sm">
        <span className="muted text-xs">{t('web.results.figure.runs')}</span> <RunRefs refs={tb.runs} />
      </p>
      <div id={detailId} hidden={!open}>
        {open &&
          (detail.isPending ? (
            <Loading />
          ) : detail.isError ? (
            <ErrorState error={detail.error} />
          ) : (
            <div className="mt-2 grid gap-2">
              <p className="muted text-xs">{t('web.results.table.tex')}</p>
              <pre className="max-h-64 overflow-auto rounded bg-stone-50 p-2 font-mono text-xs dark:bg-stone-950" data-testid={`table-tex-${tb.name}`}>
                {detail.data.tex ?? ''}
              </pre>
              {detail.data.csv_text != null && (
                <>
                  <p className="muted text-xs">{t('web.results.table.csv')}</p>
                  <pre className="max-h-48 overflow-auto rounded bg-stone-50 p-2 font-mono text-xs dark:bg-stone-950">{detail.data.csv_text}</pre>
                </>
              )}
            </div>
          ))}
      </div>
    </li>
  );
}

/** "Table from the ledger" (`POST …/tables`), optionally copied into a paper. */
function TableForm({ ws }: { ws: WorkspaceId }) {
  const tr = useT();
  const { t } = tr;
  const id = useId();
  const errorText = useErrorText();
  const runsQuery = useRuns(ws);
  const papers = usePapers(ws);
  const create = useCreateTable(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const runs = citableRuns(runsQuery.data);
  const [name, setName] = useState('');
  const [picked, setPicked] = useState<string[]>([]);
  const [metrics, setMetrics] = useState<string[]>([]);
  const [split, setSplit] = useState('');
  const [paper, setPaper] = useState('');
  const [overwrite, setOverwrite] = useState(false);
  const canSubmit = !readOnly && RESULT_NAME_RE.test(name) && metrics.length > 0 && metrics.length <= MAX_TABLE_METRICS && !create.isPending;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!canSubmit) return;
    create.mutate({ name, metrics, runs: picked, split: split.trim() || null, paper: paper || null, overwrite });
  };

  return (
    <details className="mb-4 rounded-md border border-stone-200 p-3 dark:border-stone-700/80" data-testid="table-form">
      <summary className="cursor-pointer text-sm font-medium">{t('web.results.table.form_title')}</summary>
      <form onSubmit={submit} aria-label={t('web.results.table.form_title')} className="mt-3">
        <p className="muted mb-3 text-xs">{t('web.results.table.intro')}</p>
        <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
          <Field label={t('web.results.table.name')} hint={t('web.results.name_hint')} htmlFor={`${id}-name`}>
            <input id={`${id}-name`} className="input font-mono" value={name} onChange={(e) => setName(e.target.value)} required pattern="[a-z0-9][a-z0-9_\-]{0,63}" autoComplete="off" spellCheck={false} />
          </Field>
          <Field label={t('web.results.table.paper')} hint={t('web.results.table.paper_hint')} htmlFor={`${id}-paper`}>
            <select id={`${id}-paper`} className="input" value={paper} onChange={(e) => setPaper(e.target.value)}>
              <option value="">{t('web.results.table.no_paper')}</option>
              {(papers.data ?? []).map((p) => (
                <option key={p.id} value={p.id}>
                  {`${p.id} · ${p.title}`}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <RunPicker legend={t('web.results.table.runs')} hint={t('web.results.chart.runs_hint')} runs={runs} value={picked} onChange={setPicked} max={MAX_TABLE_RUNS} />
        <MetricPicker legend={t('web.results.table.metrics')} names={useMetricNames(ws, runs, picked)} value={metrics} onChange={setMetrics} max={MAX_TABLE_METRICS} />
        <Field label={t('web.results.chart.split')} hint={t('web.results.chart.split_hint')} htmlFor={`${id}-split`}>
          <input id={`${id}-split`} className="input font-mono" value={split} onChange={(e) => setSplit(e.target.value)} maxLength={64} autoComplete="off" />
        </Field>
        <label className="mb-3 inline-flex items-center gap-2 text-sm">
          <input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} />
          {t('web.results.table.overwrite')}
        </label>
        <div>
          <button type="submit" className="btn btn-primary" disabled={!canSubmit} title={readOnly ? hint : undefined} aria-busy={create.isPending}>
            {t('web.results.table.submit')}
          </button>
        </div>
        {create.isError && (
          <p role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
            {errorText(create.error)}
          </p>
        )}
        {create.isSuccess && (
          <div role="status" className="mt-3 grid gap-1 text-sm" data-testid="table-result">
            <p>{t('web.results.table.written', { path: create.data.path })}</p>
            {create.data.paper_path && <p>{t('web.results.table.paper_copy', { path: create.data.paper_path })}</p>}
            {create.data.input ? (
              <p className="muted text-xs">
                {t('web.results.table.include')} <code>{create.data.input}</code>
              </p>
            ) : (
              <p className="muted text-xs">{t('web.results.table.copy_hint')}</p>
            )}
            {(create.data.warnings ?? []).length > 0 && (
              <ul className="grid gap-1 text-xs" aria-label={t('web.results.table.warnings')}>
                {(create.data.warnings ?? []).map((w, i) => (
                  <li key={`${w}-${i}`} className={`rounded border px-2 py-1 ${TONE_CLASSES.warning}`}>
                    {resultWarningText(tr, w)}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </form>
    </details>
  );
}
