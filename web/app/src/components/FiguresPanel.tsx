import { useId, useState, type FormEvent } from 'react';
import { isApiError, type ChartKind, type FigureInfo, type FigureStatus, type RunSummary, type WorkspaceId } from '@orange/sdk';
import { useRuns } from '../api/hooks';
import { useCreateChart, useFigure, useFigures, useRegisterFigure } from '../api/resultsHooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT, type Translator } from '../i18n/useT';
import { formatBytes, shortSha } from '../lib/bytes';
import { useClient } from '../services';
import { RunPicker, RunRefs, citableRuns, labelKeys, splitNames, useMetricNames } from './RunPicker';
import { Badge, Dialog, EmptyState, ErrorState, Field, Loading, Section, TONE_CLASSES, useErrorText, type Tone } from './ui';

/** Lower-case file name of an Orange chart or table (`orange_core.results.charts.CHART_NAME_RE`). */
export const RESULT_NAME_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;
/** Limits of `POST …/charts` (orange_core.results.charts). */
export const MAX_CHART_METRICS = 6;
export const MAX_CHART_RUNS = 40;
export const CHART_WIDTHS_MM = { min: 60, max: 200 };

const FIGURE_TONE: Record<FigureStatus, Tone> = { ok: 'success', missing: 'warning', invalid: 'danger', mismatch: 'danger', generated: 'danger' };

/** Localized chart / table warning (`code` or `code:detail`). */
export function resultWarningText(tr: Translator, warning: string): string {
  const cut = warning.indexOf(':');
  const code = cut >= 0 ? warning.slice(0, cut) : warning;
  const detail = cut >= 0 ? warning.slice(cut + 1) : '';
  return tr.tryT(`web.results.warning.${code}`, { detail }) ?? warning;
}

/** Why a figure's provenance is not valid (`papers.figure.<code>`, as the build reports it). */
export function figureProblemText(tr: Translator, f: FigureInfo): string | null {
  if (!f.problem) return null;
  const values = { figure: f.name, detail: f.problem.detail ?? '' };
  return tr.tryT(`papers.figure.${f.problem.code}`, values) ?? tr.tryT(`web.results.figure.problem.${f.problem.code}`, values) ?? f.problem.code;
}

/** Metric checkboxes (names the ticked runs have) plus a free list for other ledger names. */
export function MetricPicker({
  legend,
  names,
  value,
  onChange,
  max,
}: {
  legend: string;
  names: string[];
  value: string[];
  onChange: (next: string[]) => void;
  max: number;
}) {
  const { t } = useT();
  const id = useId();
  const extra = value.filter((m) => !names.includes(m));
  const [text, setText] = useState(extra.join(', '));
  const ticked = value.filter((m) => names.includes(m));
  const update = (nextTicked: string[], nextText: string) => onChange([...new Set([...nextTicked, ...splitNames(nextText)])]);
  return (
    <fieldset className="mb-3">
      <legend className="label">{legend}</legend>
      <p className="muted mb-1 text-xs">{t('web.results.metrics.hint', { max })}</p>
      {names.length > 0 && (
        <ul className="mb-2 flex flex-wrap gap-x-4 gap-y-1 text-sm">
          {names.map((m) => (
            <li key={m}>
              <label className="inline-flex items-center gap-1.5">
                <input
                  type="checkbox"
                  checked={ticked.includes(m)}
                  disabled={!ticked.includes(m) && value.length >= max}
                  onChange={(e) => update(e.target.checked ? [...ticked, m] : ticked.filter((x) => x !== m), text)}
                />
                <span className="font-mono text-xs">{m}</span>
              </label>
            </li>
          ))}
        </ul>
      )}
      <label className="muted text-xs" htmlFor={`${id}-more`}>
        {t('web.results.metrics.more')}
      </label>
      <input
        id={`${id}-more`}
        className="input font-mono"
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          update(ticked, e.target.value);
        }}
        autoComplete="off"
        spellCheck={false}
      />
    </fieldset>
  );
}

/**
 * Figures of `results/figures/` with their provenance (what the build checks), a preview, and the
 * "Chart from the ledger" form; figures made elsewhere can get their provenance recorded.
 */
export function FiguresPanel({ ws }: { ws: WorkspaceId }) {
  const { t } = useT();
  const figures = useFigures(ws);
  const [registering, setRegistering] = useState<FigureInfo | null>(null);
  const items = figures.data ?? [];
  return (
    <Section title={t('web.results.figures.title')} id="figures">
      <p className="muted mb-3 text-xs">{t('web.results.figures.intro')}</p>
      <ChartForm ws={ws} />
      {figures.isPending ? (
        <Loading />
      ) : figures.isError ? (
        <ErrorState error={figures.error} onRetry={() => void figures.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState>{t('web.results.figures.empty')}</EmptyState>
      ) : (
        <ul className="grid gap-3" aria-label={t('web.results.figures.list')}>
          {items.map((f) => (
            <FigureItem key={f.name} ws={ws} figure={f} onRegister={() => setRegistering(f)} />
          ))}
        </ul>
      )}
      {registering && <RegisterFigureDialog ws={ws} figure={registering} onClose={() => setRegistering(null)} />}
    </Section>
  );
}

function FigureItem({ ws, figure: f, onRegister }: { ws: WorkspaceId; figure: FigureInfo; onRegister: () => void }) {
  const tr = useT();
  const { t } = tr;
  const client = useClient();
  const { readOnly, hint } = useReadOnly(ws);
  const [open, setOpen] = useState(false);
  const detailId = useId();
  const problem = figureProblemText(tr, f);
  const isChart = f.chart !== null;
  const canRegister = !isChart && f.status !== 'generated';
  return (
    <li className="rounded-md border border-stone-200 p-3 dark:border-stone-700/80" data-testid={`figure-${f.name}`}>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-1.5">
          <span className="font-mono text-sm font-medium">{f.name}</span>
          <Badge>{f.kind.toUpperCase()}</Badge>
          <Badge tone={FIGURE_TONE[f.status]}>{t(`web.results.figure.status.${f.status}`)}</Badge>
          {isChart && <Badge tone="teal">{t('web.results.figure.orange_chart')}</Badge>}
          {f.provenance?.generator === 'author' && <Badge tone="violet">{t('web.results.figure.by_author')}</Badge>}
          {f.script_changed && <Badge tone="warning">{t('web.results.figure.script_changed')}</Badge>}
        </div>
        <span className="flex shrink-0 flex-wrap gap-1">
          {f.provenance && (
            <button type="button" className="btn btn-sm" aria-expanded={open} aria-controls={detailId} onClick={() => setOpen((v) => !v)}>
              {open ? t('web.results.figure.hide_provenance') : t('web.results.figure.show_provenance')}
            </button>
          )}
          {canRegister && (
            <button type="button" className="btn btn-sm" onClick={onRegister} disabled={readOnly} title={readOnly ? hint : undefined} aria-label={t('web.results.figure.register_named', { name: f.name })}>
              {f.provenance ? t('web.results.figure.register_again') : t('web.results.figure.register')}
            </button>
          )}
        </span>
      </div>
      <p className="muted mt-1 font-mono text-xs">
        {f.path} · {formatBytes(tr, f.bytes)}
      </p>
      {problem && <p className={`mt-2 rounded border px-2 py-1 text-xs ${TONE_CLASSES[f.status === 'missing' ? 'warning' : 'danger']}`}>{problem}</p>}
      <div className="mt-2 flex flex-wrap items-start gap-4">
        {f.preview && (
          <img
            src={client.figurePreviewUrl(ws, f.name)}
            alt={t('web.results.figure.preview_alt', { name: f.name })}
            loading="lazy"
            className="max-h-56 max-w-full rounded border border-stone-200 bg-white text-xs text-stone-700 dark:border-stone-700"
          />
        )}
        <div className="text-sm">
          <span className="muted text-xs">{t('web.results.figure.runs')}</span> <RunRefs refs={f.runs} />
        </div>
      </div>
      <div id={detailId} hidden={!open}>
        {open && f.provenance && <FigureProvenance ws={ws} figure={f} />}
      </div>
      {f.status === 'missing' && !f.provenance && <p className="muted mt-1 text-xs">{t('web.results.figure.missing_hint')}</p>}
    </li>
  );
}

function FigureProvenance({ ws, figure: f }: { ws: WorkspaceId; figure: FigureInfo }) {
  const tr = useT();
  const { t, formatDate } = tr;
  const detail = useFigure(ws, f.name, f.chart !== null);
  const p = f.provenance ?? {};
  const entries = Array.isArray(p.ledger_entries) ? p.ledger_entries : [];
  const data = detail.data?.chart_data?.data ?? [];
  return (
    <dl className="mt-3 grid grid-cols-[max-content_minmax(0,1fr)] gap-x-4 gap-y-1 text-sm" data-testid={`provenance-${f.name}`}>
      <dt className="muted">{t('web.results.prov.generator')}</dt>
      <dd>{t(p.generator === 'author' ? 'web.results.prov.generator_author' : 'web.results.prov.generator_code')}</dd>
      {p.script && (
        <>
          <dt className="muted">{t('web.results.prov.script')}</dt>
          <dd className="font-mono text-xs break-all">
            {p.script}
            {typeof p.script_sha256 === 'string' && <span className="muted" title={p.script_sha256}>{` · ${shortSha(p.script_sha256)}`}</span>}
          </dd>
        </>
      )}
      <dt className="muted">{t('web.results.prov.runs')}</dt>
      <dd>
        <RunRefs refs={f.runs} />
      </dd>
      <dt className="muted">{t('web.results.prov.entries')}</dt>
      <dd className="font-mono text-xs break-all">{entries.length > 0 ? entries.join(', ') : '—'}</dd>
      <dt className="muted">{t('web.results.prov.image_sha')}</dt>
      <dd className="font-mono text-xs" title={p.sha256}>
        {shortSha(p.sha256)}
      </dd>
      {p.created_at && (
        <>
          <dt className="muted">{t('web.results.prov.created')}</dt>
          <dd>{formatDate(p.created_at)}</dd>
        </>
      )}
      {p.note && (
        <>
          <dt className="muted">{t('web.results.prov.note')}</dt>
          <dd>{p.note}</dd>
        </>
      )}
      {f.chart && (
        <>
          <dt className="muted">{t('web.results.prov.chart')}</dt>
          <dd className="text-xs">
            {t('web.results.prov.chart_spec', {
              kind: t(`web.results.chart.kind_${f.chart.kind}`),
              metrics: f.chart.metrics.join(', '),
              x: f.chart.x,
              split: f.chart.split || '—',
            })}
          </dd>
          {data.length > 0 && (
            <>
              <dt className="muted">{t('web.results.prov.values')}</dt>
              <dd>
                <table className="data-table text-xs">
                  <caption className="sr-only">{t('web.results.prov.values')}</caption>
                  <thead>
                    <tr>
                      <th scope="col">{t('web.results.prov.col.run')}</th>
                      <th scope="col">{t('web.results.prov.col.metric')}</th>
                      <th scope="col">{t('web.results.prov.col.seed')}</th>
                      <th scope="col">{t('web.results.prov.col.value')}</th>
                      <th scope="col">{t('web.results.prov.col.entry')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {data.slice(0, 60).map((d) => (
                      <tr key={d.entry}>
                        <td className="font-mono">{d.run}</td>
                        <td className="font-mono">{d.metric}</td>
                        <td>{d.seed ?? '—'}</td>
                        <td>{tr.formatNumber(d.value, { maximumSignificantDigits: 6 })}</td>
                        <td className="font-mono">{d.entry}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </dd>
            </>
          )}
        </>
      )}
    </dl>
  );
}

/** The splits to choose from when a run has values of a metric for several (`results.ambiguous_values`). */
function ambiguousSplits(error: unknown): string[] {
  if (!isApiError(error) || error.code !== 'results.ambiguous_values') return [];
  const splits = error.details.splits;
  return Array.isArray(splits) ? splits.filter((s): s is string => typeof s === 'string' && s !== '') : [];
}

/** "Chart from the ledger": one click once runs and metrics are chosen (`POST …/charts`). */
function ChartForm({ ws }: { ws: WorkspaceId }) {
  const tr = useT();
  const { t } = tr;
  const id = useId();
  const errorText = useErrorText();
  const runsQuery = useRuns(ws);
  const create = useCreateChart(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const runs = citableRuns(runsQuery.data);
  const [name, setName] = useState('');
  const [kind, setKind] = useState<ChartKind>('bar');
  const [picked, setPicked] = useState<string[]>([]);
  const [metrics, setMetrics] = useState<string[]>([]);
  const [split, setSplit] = useState('');
  const [x, setX] = useState('run');
  const [title, setTitle] = useState('');
  const [yLabel, setYLabel] = useState('');
  const [width, setWidth] = useState('');
  const [ownWidth, setOwnWidth] = useState('');
  const [overwrite, setOverwrite] = useState(false);
  const keys = labelKeys(runs, picked);
  const names = useMetricNames(ws, runs, picked);
  const nameOk = RESULT_NAME_RE.test(name);
  const lineNeedsLabel = kind === 'line' && !x.startsWith('label:');
  const widthMm = width === 'other' ? Number(ownWidth) : width ? Number(width) : null;
  const widthOk = widthMm === null || (Number.isInteger(widthMm) && widthMm >= CHART_WIDTHS_MM.min && widthMm <= CHART_WIDTHS_MM.max);
  const canSubmit = !readOnly && nameOk && widthOk && metrics.length > 0 && metrics.length <= MAX_CHART_METRICS && !lineNeedsLabel && !create.isPending;

  const send = (chosenSplit: string) => {
    if (readOnly) return;
    create.mutate({
      name,
      kind,
      metrics,
      runs: picked,
      split: chosenSplit.trim() || null,
      x,
      title: title.trim() || null,
      y_label: yLabel.trim() || null,
      width_mm: widthMm,
      overwrite,
    });
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (canSubmit) send(split);
  };
  const splits = ambiguousSplits(create.error);

  return (
    <details className="mb-4 rounded-md border border-stone-200 p-3 dark:border-stone-700/80" data-testid="chart-form">
      <summary className="cursor-pointer text-sm font-medium">{t('web.results.chart.title')}</summary>
      <form onSubmit={submit} aria-label={t('web.results.chart.title')} className="mt-3">
        <p className="muted mb-3 text-xs">{t('web.results.chart.intro')}</p>
        <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
          <Field label={t('web.results.chart.name')} hint={t('web.results.name_hint')} htmlFor={`${id}-name`}>
            <input id={`${id}-name`} className="input font-mono" value={name} onChange={(e) => setName(e.target.value)} required pattern="[a-z0-9][a-z0-9_\-]{0,63}" autoComplete="off" spellCheck={false} />
          </Field>
          <Field label={t('web.results.chart.kind')} htmlFor={`${id}-kind`}>
            <select id={`${id}-kind`} className="input" value={kind} onChange={(e) => setKind(e.target.value as ChartKind)}>
              <option value="bar">{t('web.results.chart.kind_bar')}</option>
              <option value="line">{t('web.results.chart.kind_line')}</option>
            </select>
          </Field>
        </div>
        <RunPicker legend={t('web.results.chart.runs')} hint={t('web.results.chart.runs_hint')} runs={runs} value={picked} onChange={setPicked} max={MAX_CHART_RUNS} />
        <MetricPicker legend={t('web.results.chart.metrics')} names={names} value={metrics} onChange={setMetrics} max={MAX_CHART_METRICS} />
        <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
          <Field label={t('web.results.chart.x')} hint={kind === 'line' ? t('web.results.chart.x_hint_line') : t('web.results.chart.x_hint_bar')} htmlFor={`${id}-x`}>
            <select id={`${id}-x`} className="input" value={x} onChange={(e) => setX(e.target.value)}>
              <option value="run">{t('web.results.chart.x_run')}</option>
              {keys.map((k) => (
                <option key={k} value={`label:${k}`}>
                  {t('web.results.chart.x_label', { key: k })}
                </option>
              ))}
            </select>
          </Field>
          <Field label={t('web.results.chart.split')} hint={t('web.results.chart.split_hint')} htmlFor={`${id}-split`}>
            <input id={`${id}-split`} className="input font-mono" value={split} onChange={(e) => setSplit(e.target.value)} maxLength={64} autoComplete="off" />
          </Field>
          <Field label={t('web.results.chart.chart_title')} hint={t('web.results.chart.ascii_hint')} htmlFor={`${id}-title`}>
            <input id={`${id}-title`} className="input" value={title} onChange={(e) => setTitle(e.target.value)} maxLength={120} />
          </Field>
          <Field label={t('web.results.chart.y_label')} htmlFor={`${id}-y`}>
            <input id={`${id}-y`} className="input" value={yLabel} onChange={(e) => setYLabel(e.target.value)} maxLength={120} />
          </Field>
          <Field label={t('web.results.chart.width')} hint={t('web.results.chart.width_hint')} htmlFor={`${id}-width`}>
            <select id={`${id}-width`} className="input" value={width} onChange={(e) => setWidth(e.target.value)}>
              <option value="">{t('web.results.chart.width_default')}</option>
              <option value="88">{t('web.results.chart.width_column')}</option>
              <option value="180">{t('web.results.chart.width_page')}</option>
              <option value="other">{t('web.results.chart.width_other')}</option>
            </select>
          </Field>
          {width === 'other' && (
            <Field label={t('web.results.chart.width_mm')} hint={t('web.results.chart.width_range', CHART_WIDTHS_MM)} htmlFor={`${id}-own-width`}>
              <input id={`${id}-own-width`} className="input" type="number" min={CHART_WIDTHS_MM.min} max={CHART_WIDTHS_MM.max} required value={ownWidth} onChange={(e) => setOwnWidth(e.target.value)} />
            </Field>
          )}
        </div>
        <label className="mb-3 inline-flex items-center gap-2 text-sm">
          <input type="checkbox" checked={overwrite} onChange={(e) => setOverwrite(e.target.checked)} />
          {t('web.results.chart.overwrite')}
        </label>
        {lineNeedsLabel && <p className="muted mb-2 text-xs">{t('web.results.chart.line_needs_label')}</p>}
        <div>
          <button type="submit" className="btn btn-primary" disabled={!canSubmit} title={readOnly ? hint : undefined} aria-busy={create.isPending}>
            {t('web.results.chart.submit')}
          </button>
        </div>
        {create.isError && (
          <div role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
            <p>{errorText(create.error)}</p>
            {splits.length > 0 && (
              <div className="mt-2 flex flex-wrap items-center gap-2">
                <span className="text-xs">{t('web.results.chart.choose_split')}</span>
                {splits.map((s) => (
                  <button
                    key={s}
                    type="button"
                    className="btn btn-sm"
                    disabled={readOnly}
                    title={readOnly ? hint : undefined}
                    onClick={() => {
                      setSplit(s);
                      send(s);
                    }}
                  >
                    {t('web.results.chart.use_split', { split: s })}
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
        {create.isSuccess && (
          <div role="status" className="mt-3 grid gap-1 text-sm" data-testid="chart-result">
            <p>{t('web.results.chart.written', { path: create.data.path })}</p>
            <p className="muted text-xs">
              {t('web.results.chart.include')} <code className="break-all">{`\\includegraphics[width=\\linewidth]{figures/${create.data.name}}`}</code>
            </p>
            {(create.data.warnings ?? []).length > 0 && (
              <ul className="grid gap-1 text-xs" aria-label={t('web.results.chart.warnings')}>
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

/** Record where an image made elsewhere comes from: a plotting script over named runs / entries, or the author. */
function RegisterFigureDialog({ ws, figure, onClose }: { ws: WorkspaceId; figure: FigureInfo; onClose: () => void }) {
  const { t } = useT();
  const id = useId();
  const errorText = useErrorText();
  const runsQuery = useRuns(ws);
  const register = useRegisterFigure(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const runs: RunSummary[] = citableRuns(runsQuery.data);
  const [generator, setGenerator] = useState<'code' | 'author'>('code');
  const [script, setScript] = useState('');
  const [picked, setPicked] = useState<string[]>([]);
  const [entries, setEntries] = useState('');
  const [note, setNote] = useState('');
  const overwrite = figure.provenance !== null;
  const canSubmit = !readOnly && (generator === 'author' || (script.trim() !== '' && (picked.length > 0 || splitNames(entries).length > 0)));

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!canSubmit) return;
    register.mutate(
      {
        name: figure.name,
        body:
          generator === 'author'
            ? { generator, note: note.trim() || null, overwrite }
            : { generator, script: script.trim(), runs: picked, entries: splitNames(entries), note: note.trim() || null, overwrite },
      },
      { onSuccess: () => onClose() },
    );
  };
  const title = t('web.results.register.title', { name: figure.name });
  return (
    <Dialog open title={title} onClose={onClose}>
      <form onSubmit={submit} aria-label={title}>
        <p className="muted mb-3 text-xs">{t('web.results.register.intro')}</p>
        <fieldset className="mb-3">
          <legend className="label">{t('web.results.register.generator')}</legend>
          <label className="mr-4 inline-flex items-center gap-1.5 text-sm">
            <input type="radio" name={`${id}-gen`} checked={generator === 'code'} onChange={() => setGenerator('code')} />
            {t('web.results.prov.generator_code')}
          </label>
          <label className="inline-flex items-center gap-1.5 text-sm">
            <input type="radio" name={`${id}-gen`} checked={generator === 'author'} onChange={() => setGenerator('author')} />
            {t('web.results.prov.generator_author')}
          </label>
        </fieldset>
        {generator === 'code' && (
          <>
            <Field label={t('web.results.register.script')} hint={t('web.results.register.script_hint')} htmlFor={`${id}-script`}>
              <input id={`${id}-script`} className="input font-mono" value={script} onChange={(e) => setScript(e.target.value)} required maxLength={500} autoComplete="off" spellCheck={false} placeholder="analysis/plot_loss.py" />
            </Field>
            <RunPicker legend={t('web.results.register.runs')} runs={runs} value={picked} onChange={setPicked} />
            <Field label={t('web.results.register.entries')} hint={t('web.results.register.entries_hint')} htmlFor={`${id}-entries`}>
              <input id={`${id}-entries`} className="input font-mono" value={entries} onChange={(e) => setEntries(e.target.value)} autoComplete="off" spellCheck={false} />
            </Field>
          </>
        )}
        <Field label={t('web.results.prov.note')} htmlFor={`${id}-note`}>
          <input id={`${id}-note`} className="input" value={note} onChange={(e) => setNote(e.target.value)} maxLength={2000} />
        </Field>
        {register.isError && (
          <p role="alert" className={`mb-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
            {errorText(register.error)}
          </p>
        )}
        <div className="mt-4 flex justify-end gap-2">
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" className="btn btn-primary" disabled={!canSubmit || register.isPending} title={readOnly ? hint : undefined} aria-busy={register.isPending}>
            {t('web.results.register.submit')}
          </button>
        </div>
      </form>
    </Dialog>
  );
}
