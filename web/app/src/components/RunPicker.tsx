import type { ResultRunRef, RunSummary } from '@orange/sdk';
import { useCitableLedger } from '../api/hooks';
import { useT } from '../i18n/useT';
import { Badge } from './ui';

/** Citable runs, newest id first (void runs can never be shown or cited). */
export function citableRuns(runs: RunSummary[] | undefined): RunSummary[] {
  return [...(runs ?? [])].filter((r) => r.citable).sort((a, b) => b.id.localeCompare(a.id));
}

/**
 * Metric names of the given runs (all citable runs when none is ticked), sorted. In the list of runs a metric with
 * several values reads `accuracy/test#0` (split, seed); its name is then in the ledger only, as `/` and `#` may be part
 * of a name.
 */
export function useMetricNames(ws: string, runs: RunSummary[], ticked: string[]): string[] {
  const pool = ticked.length > 0 ? runs.filter((r) => ticked.includes(r.id)) : runs;
  const shown = [...new Set(pool.flatMap((r) => Object.keys(r.metrics ?? {})))];
  const composed = (name: string) => /[/#]/.test(name);
  const ledger = useCitableLedger(ws, shown.some(composed));
  const ids = new Set(pool.map((r) => r.id));
  const named = ledger.data?.items.filter((e) => ids.has(e.run_id)).map((e) => e.name) ?? [];
  return [...new Set([...shown.filter((name) => !composed(name)), ...named])].sort();
}

/** Label keys of the given runs (for `x = label:<key>`), sorted. */
export function labelKeys(runs: RunSummary[], ticked: string[]): string[] {
  const pool = ticked.length > 0 ? runs.filter((r) => ticked.includes(r.id)) : runs;
  return [...new Set(pool.flatMap((r) => Object.keys(r.labels ?? {})))].sort();
}

/** Comma- or space-separated names → a clean list without duplicates. */
export function splitNames(text: string): string[] {
  return [...new Set(text.split(/[,\s]+/).map((s) => s.trim()).filter(Boolean))];
}

/**
 * Checkbox list of the workspace's citable runs (`legend` names the group). Each row shows the
 * experiment, the "for paper" mark, the labels and the metric names the run has.
 */
export function RunPicker({
  legend,
  hint,
  runs,
  value,
  onChange,
  max,
}: {
  legend: string;
  hint?: string;
  runs: RunSummary[];
  value: string[];
  onChange: (next: string[]) => void;
  max?: number;
}) {
  const { t, label } = useT();
  const toggle = (id: string, on: boolean) => onChange(on ? [...value, id] : value.filter((x) => x !== id));
  return (
    <fieldset className="mb-3">
      <legend className="label">{legend}</legend>
      {hint && <p className="muted mb-1 text-xs">{hint}</p>}
      {runs.length === 0 ? (
        <p className="muted text-sm">{t('web.results.runs.none')}</p>
      ) : (
        <ul className="grid max-h-48 gap-1 overflow-y-auto rounded-md border border-stone-200 p-2 text-sm dark:border-stone-800">
          {runs.map((r) => {
            const checked = value.includes(r.id);
            const labels = Object.entries(r.labels ?? {}).map(([k, v]) => `${k}=${v}`);
            return (
              <li key={r.id}>
                <label className="inline-flex flex-wrap items-center gap-2">
                  <input
                    type="checkbox"
                    checked={checked}
                    disabled={!checked && max !== undefined && value.length >= max}
                    onChange={(e) => toggle(r.id, e.target.checked)}
                  />
                  <span className="font-mono text-xs">{r.id}</span>
                  <span className="muted text-xs">{r.experiment_id}</span>
                  {r.mark === 'for_paper' && <Badge tone="accent">{label('compute.mark.for_paper')}</Badge>}
                  {labels.length > 0 && <span className="muted text-xs">{labels.join(', ')}</span>}
                  <span className="muted text-xs">{Object.keys(r.metrics ?? {}).join(', ')}</span>
                </label>
              </li>
            );
          })}
        </ul>
      )}
    </fieldset>
  );
}

/** Runs named by a figure's or table's provenance, with their current marks. */
export function RunRefs({ refs }: { refs: ResultRunRef[] }) {
  const { t, label } = useT();
  if (refs.length === 0) return <span className="muted">—</span>;
  return (
    <span className="inline-flex flex-wrap gap-1">
      {refs.map((r) => (
        <span key={r.id} className="inline-flex items-center gap-1">
          <span className="font-mono text-xs">{r.id}</span>
          {!r.exists ? (
            <Badge tone="danger">{t('web.results.runs.unknown')}</Badge>
          ) : r.mark === 'void' ? (
            <Badge tone="danger">{label('compute.mark.void')}</Badge>
          ) : r.mark === 'for_paper' ? (
            <Badge tone="accent">{label('compute.mark.for_paper')}</Badge>
          ) : null}
        </span>
      ))}
    </span>
  );
}
