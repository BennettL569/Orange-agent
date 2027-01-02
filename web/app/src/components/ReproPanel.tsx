import { useId, useState, type FormEvent } from 'react';
import type { ReproResult, ReproWarning, WorkspaceId } from '@orange/sdk';
import { usePapers, useRuns } from '../api/hooks';
import { useExportRepro } from '../api/resultsHooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT, type Translator } from '../i18n/useT';
import { formatBytes } from '../lib/bytes';
import { useClient } from '../services';
import { RunPicker, citableRuns } from './RunPicker';
import { ErrorState, Field, Section, TONE_CLASSES } from './ui';

/** Localized reproduction-package warning (args `run`, `detail`). */
export function reproWarningText(tr: Translator, w: ReproWarning): string {
  return tr.tryT(`web.results.repro.warning.${w.code}`, { run: w.run ?? '', detail: w.detail ?? '' }) ?? `${w.code}${w.run ? ` (${w.run})` : ''}`;
}

/** Result of `POST …/repro`: where it was written, a download link, what it holds, what was left out, warnings. */
export function ReproResultView({ ws, result }: { ws: WorkspaceId; result: ReproResult }) {
  const tr = useT();
  const { t, label } = tr;
  const client = useClient();
  const m = result.manifest;
  return (
    <div className="mt-3 grid gap-2 text-sm" role="status" data-testid="repro-result">
      <p>
        {t('web.results.repro.written', { path: result.relative_path ?? result.path })}{' '}
        {result.zip && result.in_workspace && (
          <a href={client.reproDownloadUrl(ws, result.name)} download={result.name}>
            {t('web.results.repro.download')}
          </a>
        )}
      </p>
      <p className="muted text-xs">
        {t('web.results.repro.contents', {
          runs: m.runs.length,
          values: m.values,
          figures: m.figures,
          tables: m.tables,
          datasets: m.datasets,
          files: result.files,
          size: formatBytes(tr, result.bytes),
        })}
      </p>
      {m.runs.length > 0 && <p className="text-xs">{t('web.results.repro.runs', { runs: m.runs.join(', ') })}</p>}
      <p className="muted text-xs">{t('web.results.repro.no_data')}</p>
      {m.excluded.length > 0 && (
        <details className="text-xs">
          <summary className="cursor-pointer">{t('web.results.repro.excluded', { count: m.excluded.length })}</summary>
          <ul className="mt-1 grid gap-0.5">
            {m.excluded.map((e, i) => (
              <li key={`${e.item}-${i}`}>
                <span className="font-mono">{e.item}</span> — {label([`web.results.repro.reason.${e.reason}`, `repro.readme.snapshot_${e.reason}`])}
              </li>
            ))}
          </ul>
        </details>
      )}
      {result.warnings.length > 0 && (
        <ul className="grid gap-1 text-xs" aria-label={t('web.results.repro.warnings')}>
          {result.warnings.map((w, i) => (
            <li key={`${w.code}-${w.run ?? ''}-${i}`} className={`rounded border px-2 py-1 ${TONE_CLASSES.warning}`}>
              {reproWarningText(tr, w)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

/** What a package may leave out; the fields of `ReproRequest`. */
const ALL_INCLUDED = { zip: true, include_code: true, include_plan: true };
type Options = typeof ALL_INCLUDED;

/** Export options shared by the page form and the paper's button. */
function ReproOptions({ value, onChange }: { value: Options; onChange: (v: Options) => void }) {
  const { t } = useT();
  const box = (key: keyof Options, text: string) => (
    <label className="inline-flex items-center gap-2">
      <input type="checkbox" checked={value[key]} onChange={(e) => onChange({ ...value, [key]: e.target.checked })} />
      {text}
    </label>
  );
  return (
    <div className="mb-3 flex flex-wrap gap-x-5 gap-y-1 text-sm">
      {box('zip', t('web.results.repro.zip'))}
      {box('include_code', t('web.results.repro.include_code'))}
      {box('include_plan', t('web.results.repro.include_plan'))}
    </div>
  );
}

/** "Reproduction package" on the Data & figures page: for a paper or for chosen runs. */
export function ReproPanel({ ws }: { ws: WorkspaceId }) {
  const { t } = useT();
  const id = useId();
  const papers = usePapers(ws);
  const runsQuery = useRuns(ws);
  const exportRepro = useExportRepro(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const runs = citableRuns(runsQuery.data);
  const [scope, setScope] = useState<'paper' | 'runs'>('paper');
  const [paper, setPaper] = useState('');
  const [picked, setPicked] = useState<string[]>([]);
  const [options, setOptions] = useState(ALL_INCLUDED);
  const paperList = papers.data ?? [];
  const chosenPaper = paper || paperList[0]?.id || '';
  const canSubmit = (scope === 'paper' ? chosenPaper !== '' : picked.length > 0) && !exportRepro.isPending && !readOnly;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!canSubmit) return;
    exportRepro.mutate(scope === 'paper' ? { paper: chosenPaper, ...options } : { runs: picked, ...options });
  };

  return (
    <Section title={t('web.results.repro.title')} id="repro">
      <p className="muted mb-3 text-xs">{t('web.results.repro.intro')}</p>
      <form onSubmit={submit} aria-label={t('web.results.repro.title')}>
        <fieldset className="mb-3">
          <legend className="label">{t('web.results.repro.scope')}</legend>
          <label className="mr-4 inline-flex items-center gap-1.5 text-sm">
            <input type="radio" name={`${id}-scope`} checked={scope === 'paper'} onChange={() => setScope('paper')} />
            {t('web.results.repro.scope_paper')}
          </label>
          <label className="inline-flex items-center gap-1.5 text-sm">
            <input type="radio" name={`${id}-scope`} checked={scope === 'runs'} onChange={() => setScope('runs')} />
            {t('web.results.repro.scope_runs')}
          </label>
        </fieldset>
        {scope === 'paper' ? (
          <Field label={t('web.results.repro.paper')} htmlFor={`${id}-paper`}>
            <select id={`${id}-paper`} className="input" value={chosenPaper} onChange={(e) => setPaper(e.target.value)}>
              {paperList.length === 0 && <option value="">{t('web.results.repro.no_papers')}</option>}
              {paperList.map((p) => (
                <option key={p.id} value={p.id}>
                  {`${p.id} · ${p.title}`}
                </option>
              ))}
            </select>
          </Field>
        ) : (
          <RunPicker legend={t('web.results.repro.runs_legend')} runs={runs} value={picked} onChange={setPicked} max={200} />
        )}
        <ReproOptions value={options} onChange={setOptions} />
        <button type="submit" className="btn btn-primary" disabled={!canSubmit} aria-busy={exportRepro.isPending} title={readOnly ? hint : undefined}>
          {t('web.results.repro.export')}
        </button>
      </form>
      {exportRepro.isError && (
        <div className="mt-3">
          <ErrorState error={exportRepro.error} />
        </div>
      )}
      {exportRepro.isSuccess && <ReproResultView ws={ws} result={exportRepro.data} />}
    </Section>
  );
}

/** The paper page's "Reproduction package" box: everything behind this paper, in one click. */
export function PaperReproPanel({ ws, paperId }: { ws: WorkspaceId; paperId: string }) {
  const { t } = useT();
  const exportRepro = useExportRepro(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const [options, setOptions] = useState(ALL_INCLUDED);
  return (
    <Section title={t('web.results.repro.title')} id="paper-repro">
      <p className="muted mb-3 text-xs">{t('web.results.repro.paper_intro')}</p>
      <ReproOptions value={options} onChange={setOptions} />
      <button
        type="button"
        className="btn"
        disabled={exportRepro.isPending || readOnly}
        title={readOnly ? hint : undefined}
        aria-busy={exportRepro.isPending}
        onClick={() => exportRepro.mutate({ paper: paperId, ...options })}
      >
        {t('web.results.repro.export_paper')}
      </button>
      {exportRepro.isError && (
        <div className="mt-3">
          <ErrorState error={exportRepro.error} />
        </div>
      )}
      {exportRepro.isSuccess && <ReproResultView ws={ws} result={exportRepro.data} />}
    </Section>
  );
}
