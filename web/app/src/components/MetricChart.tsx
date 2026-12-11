import { useId, useState } from 'react';
import { useT } from '../i18n/useT';
import { DASH_PATTERNS, SERIES_COLORS, linePath, linearScale, logScale, niceTicks } from '../lib/chart';

export interface ChartSeries {
  label: string;
  points: [number, number][];
  downsampled?: boolean;
}

const W = 640;
const H = 360;
const M = { top: 16, right: 16, bottom: 40, left: 56 };

/**
 * A metric curve chart in plain SVG (no chart library): responsive `viewBox`, ~5 "nice" ticks per axis
 * with labels, up to 8 series told apart by colour AND dash pattern, a legend, a localized `role="img"`
 * summary, and a `<details>` table fallback. `logY` is only offered by the caller when every value > 0.
 */
export function MetricChart({
  metric,
  series,
  xKind,
  logY = false,
}: {
  metric: string;
  series: ChartSeries[];
  xKind: 'step' | 'index';
  logY?: boolean;
}) {
  const { t, formatNumber } = useT();
  const [showTable, setShowTable] = useState(false);
  const captionId = useId();
  const shown = series.slice(0, 8);
  const all = shown.flatMap((s) => s.points);
  if (all.length === 0) return <p className="muted text-sm">{t('web.chart.empty')}</p>;

  const xs = all.map(([x]) => x);
  const ys = all.map(([, y]) => y);
  const xMin = Math.min(...xs);
  const xMax = Math.max(...xs);
  const yMin = Math.min(...ys);
  const yMax = Math.max(...ys);
  const xTicks = niceTicks(xMin, xMax, 5);
  const yTicks = logY ? niceLogTicks(yMin, yMax) : niceTicks(yMin, yMax, 5);
  const x0 = xTicks[0]!;
  const x1 = xTicks[xTicks.length - 1]!;
  const y0 = yTicks[0]!;
  const y1 = yTicks[yTicks.length - 1]!;
  const sx = linearScale(x0, x1, M.left, W - M.right);
  const sy = logY ? logScale(y0, y1, H - M.bottom, M.top) : linearScale(y0, y1, H - M.bottom, M.top);
  const xLabel = t(xKind === 'step' ? 'web.chart.x_step' : 'web.chart.x_index');

  return (
    <figure className="m-0" aria-labelledby={captionId}>
      <svg
        viewBox={`0 0 ${W} ${H}`}
        className="h-auto w-full"
        role="img"
        aria-label={t('web.chart.aria', { metric, count: shown.length })}
      >
        {/* grid + y ticks */}
        {yTicks.map((v) => (
          <g key={`y${v}`}>
            <line x1={M.left} x2={W - M.right} y1={sy(v)} y2={sy(v)} className="stroke-stone-200 dark:stroke-stone-700" strokeWidth={1} />
            <text x={M.left - 8} y={sy(v) + 4} textAnchor="end" className="fill-stone-500 dark:fill-stone-400" fontSize={11}>
              {formatNumber(v, { maximumSignificantDigits: 4 })}
            </text>
          </g>
        ))}
        {/* x ticks */}
        {xTicks.map((v) => (
          <g key={`x${v}`}>
            <line x1={sx(v)} x2={sx(v)} y1={H - M.bottom} y2={H - M.bottom + 5} className="stroke-stone-400 dark:stroke-stone-500" strokeWidth={1} />
            <text x={sx(v)} y={H - M.bottom + 18} textAnchor="middle" className="fill-stone-500 dark:fill-stone-400" fontSize={11}>
              {formatNumber(v, { maximumSignificantDigits: 4 })}
            </text>
          </g>
        ))}
        {/* axes */}
        <line x1={M.left} x2={W - M.right} y1={H - M.bottom} y2={H - M.bottom} className="stroke-stone-400 dark:stroke-stone-500" strokeWidth={1} />
        <line x1={M.left} x2={M.left} y1={M.top} y2={H - M.bottom} className="stroke-stone-400 dark:stroke-stone-500" strokeWidth={1} />
        <text x={(M.left + W - M.right) / 2} y={H - 4} textAnchor="middle" className="fill-stone-500 dark:fill-stone-400" fontSize={12}>
          {xLabel}
        </text>
        <text x={14} y={(M.top + H - M.bottom) / 2} textAnchor="middle" className="fill-stone-500 dark:fill-stone-400" fontSize={12} transform={`rotate(-90 14 ${(M.top + H - M.bottom) / 2})`}>
          {metric}
        </text>
        {/* series */}
        {shown.map((s, i) => (
          <path
            key={s.label}
            d={linePath(s.points, sx, sy)}
            fill="none"
            stroke={SERIES_COLORS[i % SERIES_COLORS.length]}
            strokeWidth={2}
            strokeDasharray={DASH_PATTERNS[i % DASH_PATTERNS.length]}
            data-testid={`curve-path-${i}`}
          />
        ))}
      </svg>
      <figcaption id={captionId} className="mt-2 flex flex-wrap gap-x-4 gap-y-1 text-xs">
        {shown.map((s, i) => (
          <span key={s.label} className="inline-flex items-center gap-1.5">
            <svg width="22" height="8" aria-hidden="true">
              <line x1="0" y1="4" x2="22" y2="4" stroke={SERIES_COLORS[i % SERIES_COLORS.length]} strokeWidth={2} strokeDasharray={DASH_PATTERNS[i % DASH_PATTERNS.length]} />
            </svg>
            {s.label}
            {s.downsampled && <span className="muted">({t('web.chart.downsampled')})</span>}
          </span>
        ))}
        {series.length > shown.length && (
          <span className="muted" data-testid="chart-series-hidden">{t('web.chart.series_hidden', { count: series.length - shown.length })}</span>
        )}
      </figcaption>
      <details className="mt-2 text-xs" open={showTable} onToggle={(e) => setShowTable((e.currentTarget as HTMLDetailsElement).open)}>
        <summary className="cursor-pointer">{t(showTable ? 'web.chart.table_hide' : 'web.chart.table_toggle')}</summary>
        <div className="mt-2 max-h-64 overflow-auto">
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">{t('web.chart.col.x')}</th>
                {shown.map((s) => (
                  <th key={s.label} scope="col">{s.label}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {tableRows(shown).map((row, i) => (
                <tr key={i}>
                  <td className="font-mono">{formatNumber(row.x, { maximumSignificantDigits: 6 })}</td>
                  {row.values.map((v, k) => (
                    <td key={k} className="font-mono">{v === null ? '—' : formatNumber(v, { maximumSignificantDigits: 6 })}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </details>
    </figure>
  );
}

/** Log-axis ticks: powers of ten covering [min, max]. */
function niceLogTicks(min: number, max: number): number[] {
  const lo = Math.floor(Math.log10(Math.max(min, Number.MIN_VALUE)));
  const hi = Math.ceil(Math.log10(Math.max(max, Number.MIN_VALUE)));
  const ticks: number[] = [];
  for (let e = lo; e <= hi; e++) ticks.push(10 ** e);
  return ticks.length >= 2 ? ticks : [10 ** lo, 10 ** (lo + 1)];
}

/** Rows of the fallback table: the union of x values, each series' y at that x (null when absent). */
function tableRows(series: ChartSeries[]): { x: number; values: (number | null)[] }[] {
  const maps = series.map((s) => new Map(s.points));
  const xs = [...new Set(series.flatMap((s) => s.points.map(([x]) => x)))].sort((a, b) => a - b);
  return xs.map((x) => ({
    x,
    values: maps.map((m) => m.get(x) ?? null),
  }));
}
