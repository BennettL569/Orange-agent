/**
 * Pure helpers of the metric chart (plain SVG, no chart library): "nice" axis ticks, linear and log
 * scales, and path building. Kept framework-free so they can be unit-tested.
 */

/** A "nice" step (1/2/5 × 10^n) at or above `raw`. */
export function niceStep(raw: number): number {
  if (!Number.isFinite(raw) || raw <= 0) return 1;
  const exp = Math.floor(Math.log10(raw));
  const frac = raw / 10 ** exp;
  const nice = frac <= 1 ? 1 : frac <= 2 ? 2 : frac <= 5 ? 5 : 10;
  return nice * 10 ** exp;
}

/** ~`count` round ticks covering [min, max] (always includes a tick at each end of the padded range). */
export function niceTicks(min: number, max: number, count = 5): number[] {
  if (!Number.isFinite(min) || !Number.isFinite(max)) return [0, 1];
  if (min === max) {
    const pad = min === 0 ? 1 : Math.abs(min) * 0.1;
    min -= pad;
    max += pad;
  }
  if (min > max) [min, max] = [max, min];
  const step = niceStep((max - min) / Math.max(1, count - 1));
  const start = Math.floor(min / step) * step;
  const end = Math.ceil(max / step) * step;
  const ticks: number[] = [];
  for (let v = start; v <= end + step / 1e6; v += step) ticks.push(Number(v.toFixed(12)));
  return ticks;
}

/** A linear map from [d0, d1] to [r0, r1]. */
export function linearScale(d0: number, d1: number, r0: number, r1: number): (v: number) => number {
  const span = d1 - d0 || 1;
  return (v) => r0 + ((v - d0) / span) * (r1 - r0);
}

/** A base-10 log map from [d0, d1] (both > 0) to [r0, r1]; values ≤ 0 clamp to the low end. */
export function logScale(d0: number, d1: number, r0: number, r1: number): (v: number) => number {
  const lo = Math.log10(Math.max(d0, Number.MIN_VALUE));
  const hi = Math.log10(Math.max(d1, Number.MIN_VALUE));
  const span = hi - lo || 1;
  return (v) => r0 + ((Math.log10(Math.max(v, Number.MIN_VALUE)) - lo) / span) * (r1 - r0);
}

/** An SVG path through `points` mapped by `xs` / `ys` (rounded to 2 decimals). */
export function linePath(points: readonly [number, number][], xs: (v: number) => number, ys: (v: number) => number): string {
  return points
    .map(([x, y], i) => `${i === 0 ? 'M' : 'L'}${xs(x).toFixed(2)} ${ys(y).toFixed(2)}`)
    .join(' ');
}

/** Distinct dash patterns so series are never told apart by colour alone (up to 8). */
export const DASH_PATTERNS: readonly (string | undefined)[] = [
  undefined,
  '6 3',
  '2 3',
  '8 3 2 3',
  '10 4',
  '2 2 6 2',
  '12 3 2 3 2 3',
  '4 4',
];

/** Series colours that read in both light and dark mode (mid-tone, saturated). */
export const SERIES_COLORS: readonly string[] = [
  '#2563eb', // blue
  '#dc2626', // red
  '#059669', // emerald
  '#d97706', // amber
  '#7c3aed', // violet
  '#0891b2', // cyan
  '#db2777', // pink
  '#65a30d', // lime
];
