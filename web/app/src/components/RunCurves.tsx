import { useMemo, useState } from 'react';
import type { RunCurves } from '@orange/sdk';
import { useT } from '../i18n/useT';
import { curveMetricUnion, splitsForMetric } from '../lib/runs';
import { MetricChart, type ChartSeries } from './MetricChart';
import { ErrorState, Loading } from './ui';

export interface CurveEntry {
  runId: string;
  curves: RunCurves | undefined;
  isPending?: boolean;
  isError?: boolean;
  error?: unknown;
  refetch?: () => void;
}

/**
 * The curves overlay of the compare view (and a single run): choose a metric (union of the runs' curve
 * names) and a split when there are several; one line per run (and per seed when a run logged several),
 * a legend, x = step or index, optional log y (only when every value > 0), a "no curve logged" note per
 * run without that curve, and a note when a series was downsampled.
 */
export function CurvesOverlay({ entries }: { entries: CurveEntry[] }) {
  const { t } = useT();
  const ready = entries.filter((e) => e.curves);
  const failed = entries.filter((e) => e.isError);
  const metrics = useMemo(() => curveMetricUnion(ready.map((e) => e.curves!)), [ready]);
  const [metric, setMetric] = useState<string | null>(null);
  const [split, setSplit] = useState<string>('all');
  const [logY, setLogY] = useState(false);
  const chosenMetric = metric ?? metrics[0] ?? null;

  if (entries.some((e) => e.isPending)) return <Loading />;

  const allSeries = ready.flatMap((e) => e.curves!.series);
  const splits = chosenMetric ? splitsForMetric(allSeries, chosenMetric) : [];
  const chosenSplit = splits.includes(split) ? split : 'all';
  const matching = ready.map((e) => ({
    runId: e.runId,
    series: e.curves!.series.filter((s) => s.name === chosenMetric && (chosenSplit === 'all' || s.split === chosenSplit)),
  }));
  const plotted = matching.filter((m) => m.series.length > 0);
  const missing = matching.filter((m) => m.series.length === 0);
  // never draw steps and indices on one axis: keep the first x kind, list the others
  const xKind = plotted[0]?.series[0]?.x ?? 'index';
  const otherXRuns = new Set<string>();
  const chartSeries: ChartSeries[] = [];
  for (const m of plotted) {
    for (const s of m.series) {
      if (s.x !== xKind) {
        otherXRuns.add(m.runId);
        continue;
      }
      chartSeries.push({
        label: m.series.length > 1 && s.seed != null ? t('web.runs.curves.legend_seed', { id: m.runId, seed: s.seed }) : m.runId,
        points: s.points,
        downsampled: s.downsampled,
      });
    }
  }
  const allPositive = chartSeries.length > 0 && chartSeries.every((s) => s.points.every(([, y]) => y > 0));
  const anyDownsampled = plotted.some((m) => m.series.some((s) => s.downsampled));
  const useLog = logY && allPositive;

  return (
    <div className="grid gap-3">
      {failed.length > 0 && (
        <div className="grid gap-2">
          {failed.map((e) => (
            <ErrorState key={e.runId} error={e.error} onRetry={e.refetch ? () => e.refetch!() : undefined} />
          ))}
        </div>
      )}
      {!chosenMetric ? (
        <p className="muted text-sm">{t('web.run.curves.empty')}</p>
      ) : (
        <>
          <div className="flex flex-wrap items-end gap-3 text-sm">
            <label className="inline-flex flex-col gap-1">
              <span className="label">{t('web.runs.curves.metric')}</span>
              <select className="input w-auto" value={chosenMetric} onChange={(e) => setMetric(e.target.value)}>
                {metrics.map((m) => (
                  <option key={m} value={m}>{m}</option>
                ))}
              </select>
            </label>
            {splits.length > 1 && (
              <label className="inline-flex flex-col gap-1">
                <span className="label">{t('web.runs.curves.split')}</span>
                <select className="input w-auto" value={chosenSplit} onChange={(e) => setSplit(e.target.value)}>
                  <option value="all">{t('web.runs.curves.all_splits')}</option>
                  {splits.map((s) => (
                    <option key={s} value={s}>{s}</option>
                  ))}
                </select>
              </label>
            )}
            {allPositive && (
              <label className="inline-flex items-center gap-2">
                <input type="checkbox" checked={useLog} onChange={(e) => setLogY(e.target.checked)} />
                {t('web.runs.curves.log_y')}
              </label>
            )}
            <span className="muted text-xs">{t(xKind === 'step' ? 'web.runs.curves.x_step' : 'web.runs.curves.x_index')}</span>
          </div>
          {chartSeries.length > 0 ? (
            <MetricChart metric={chosenMetric} series={chartSeries} xKind={xKind} logY={useLog} />
          ) : (
            <p className="muted text-sm">{t('web.chart.empty')}</p>
          )}
          {anyDownsampled && <p className="muted text-xs">{t('web.runs.curves.downsampled')}</p>}
          {otherXRuns.size > 0 && (
            <p className="muted text-xs">{t('web.chart.other_x_kind', { runs: [...otherXRuns].join(', ') })}</p>
          )}
          {missing.length > 0 && (
            <ul className="muted grid gap-0.5 text-xs">
              {missing.map((m) => (
                <li key={m.runId}>{t('web.runs.curves.no_curve', { id: m.runId })}</li>
              ))}
            </ul>
          )}
        </>
      )}
    </div>
  );
}
