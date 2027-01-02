import { useEffect, useState } from 'react';
import { Link, useNavigate } from 'react-router';
import { isApiError, type ImportRunPlan, type ImportRunResult } from '@orange/sdk';
import { useComputeBackends, usePoints } from '../api/hooks';
import { usePlan } from '../api/planHooks';
import { useExperiments, useImportRun } from '../api/runsHooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT, type Translator } from '../i18n/useT';
import { itemText, listed, notCounted, progressText, questionText, valueText } from '../lib/plan';
import { dataWarningText } from './DatasetsPanel';
import { useToast } from './Toasts';
import { Dialog, Field, TONE_CLASSES, useErrorText } from './ui';

/**
 * Import one folder of results. With `point` the research point is chosen already, and its experiment plan
 * names the experiment; after the import the dialog says what of that plan is still to run.
 */
export function ImportRunDialog({ ws, point: preset = '', onClose }: { ws: string; point?: string; onClose: () => void }) {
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
  const [result, setResult] = useState<ImportRunResult | null>(null);
  const [path, setPath] = useState('');
  const [chosen, setExperiment] = useState<string | null>(null);
  const [title, setTitle] = useState('');
  const [point, setPoint] = useState(preset);
  const planned = usePlan(ws, point, point !== '').data?.current?.experiment_id;
  const experiment = chosen ?? planned ?? '';
  const [backend, setBackend] = useState('local');
  const [labels, setLabels] = useState('');
  const [forPaper, setForPaper] = useState(false);
  const [duplicate, setDuplicate] = useState<{ run: string } | null>(null);
  const [again, setAgain] = useState(0);
  const base = `/w/${encodeURIComponent(ws)}`;
  useEffect(() => {
    if (again > 0) document.getElementById('import-path')?.focus();
  }, [again]);

  const parseLabels = () =>
    Object.fromEntries(
      labels.split('\n').map((l) => l.trim()).filter(Boolean).map((l) => {
        const i = l.indexOf('=');
        return i < 0 ? [l, ''] : [l.slice(0, i).trim(), l.slice(i + 1).trim()];
      }),
    );

  /** Without a title the server would take the experiment of the plan; whoever asked for a new one gets the name it gives otherwise. */
  const newTitle = () => title.trim() || (chosen === '' ? path.trim().split(/[\\/]/).filter(Boolean).at(-1) : undefined);

  const submit = (allowDuplicate: boolean) => {
    if (readOnly || !path.trim()) return;
    importRun.mutate(
      {
        path: path.trim(),
        experiment: experiment || undefined,
        title: experiment ? undefined : newTitle(),
        point: point || undefined,
        backend: backend || undefined,
        labels: parseLabels(),
        mark: forPaper ? 'for_paper' : undefined,
        allow_duplicate: allowDuplicate,
      },
      {
        onSuccess: (res) => {
          if (res.warnings.length === 0 && !res.plan) {
            toast.push({ kind: 'success', message: t('web.runs.import.done', { folder: res.run.folder, id: res.run.id }) });
            onClose();
            navigate(`${base}/runs/${encodeURIComponent(res.run.id)}`);
          } else {
            // keep the dialog open in a result step: warnings, and what of the plan is still to run
            setResult(res);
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

  /** Every choice stays except the folder; a new experiment was made once and takes the next runs too. */
  const another = () => {
    setExperiment(result!.experiment.id);
    setPath('');
    setDuplicate(null);
    setResult(null);
    setAgain(again + 1);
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
            <button type="button" className={`btn ${result.plan ? '' : 'btn-primary'}`} onClick={() => openRun(result.run.id)} data-testid="import-open-run">
              {t('web.runs.import.open_run', { id: result.run.id })}
            </button>
            <button type="button" className={`btn ${result.plan ? 'btn-primary' : ''}`} onClick={another}>
              {t('web.runs.import.another')}
            </button>
          </>
        }
      >
        <p className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.success}`} data-testid="import-done">
          {t('web.runs.import.done', { folder: result.run.folder, id: result.run.id })}
        </p>
        <p className="mb-3 text-sm">{t('web.runs.import.into', { experiment: `${result.experiment.id} · ${result.experiment.title}` })}</p>
        {result.plan && <AfterImport plan={result.plan} to={`${base}/points/${result.run.point_id}/plan`} onLeave={onClose} />}
        {result.warnings.length > 0 && (
          <div data-testid="import-warnings">
            <p className="label">{t('web.runs.import.warnings')}</p>
            <ul className="muted grid gap-0.5 text-xs">
              {result.warnings.map((w) => (
                <li key={w}>{warningText(w, tr)}</li>
              ))}
            </ul>
          </div>
        )}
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
      <Field label={t('web.runs.import.point')} htmlFor="import-point">
        <select id="import-point" className="input" value={point} onChange={(e) => { setPoint(e.target.value); setExperiment(null); }}>
          <option value="">{t('web.runs.import.no_point')}</option>
          {point !== '' && !points.data?.some((p) => p.id === point) && <option value={point}>{point}</option>}
          {(points.data ?? []).map((p) => (
            <option key={p.id} value={p.id}>{p.id} · {p.title}</option>
          ))}
        </select>
      </Field>
      <Field label={t('web.runs.import.path')} hint={t('web.runs.import.path_hint')} htmlFor="import-path">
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

/** What the run is in the plan, what is still to run, and what only the user can say. */
function AfterImport({ plan, to, onLeave }: { plan: ImportRunPlan; to: string; onLeave: () => void }) {
  const tr = useT();
  const { t } = tr;
  const { item } = plan;
  const what = item.kind === null ? t('web.runs.import.plan.not_said') : item.kind === 'none' ? t('web.plan.runs.none') : valueText(tr, itemText(tr, item.kind, item.name), listed(tr, plan.datasets));
  return (
    <div className="mb-3 grid gap-1 text-sm" data-testid="import-plan">
      <p>
        {t('web.runs.import.plan.item', { item: what })} {plan.not_counted && t('web.plan.runs.not_counted', { why: notCounted(tr, plan.not_counted) })}
      </p>
      <p className="font-medium">{progressText(tr, plan.got, plan.wanted, plan.to_run)}</p>
      {plan.questions.map((q) => (
        <p key={JSON.stringify(q)}>{questionText(tr, q)}</p>
      ))}
      <p>
        <Link to={to} onClick={onLeave}>{t(plan.questions.length ? 'web.runs.import.plan.answer' : 'web.runs.import.plan.open')}</Link>
      </p>
    </div>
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
