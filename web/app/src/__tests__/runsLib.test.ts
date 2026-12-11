import { describe, expect, it } from 'vitest';
import { DASH_PATTERNS, SERIES_COLORS, linePath, linearScale, logScale, niceStep, niceTicks } from '../lib/chart';
import { costParts, curveMetricUnion, durationParts, durationSeconds, metricUnion, seedsLabel, splitsForMetric } from '../lib/runs';
import type { CurveSeries, RunSummary } from '@orange/sdk';

describe('chart helpers', () => {
  it('niceStep rounds up to 1/2/5 × 10^n', () => {
    expect(niceStep(0.013)).toBe(0.02);
    expect(niceStep(3)).toBe(5);
    expect(niceStep(7)).toBe(10);
    expect(niceStep(120)).toBe(200);
  });

  it('niceTicks covers the range with ~5 round ticks', () => {
    const ticks = niceTicks(0, 1, 5);
    expect(ticks[0]).toBeLessThanOrEqual(0);
    expect(ticks[ticks.length - 1]).toBeGreaterThanOrEqual(1);
    expect(ticks.length).toBeGreaterThanOrEqual(3);
    expect(ticks.length).toBeLessThanOrEqual(8);
    // a flat range is padded, not collapsed
    expect(niceTicks(5, 5).length).toBeGreaterThanOrEqual(2);
  });

  it('linearScale maps the domain to the range', () => {
    const s = linearScale(0, 10, 0, 100);
    expect(s(0)).toBe(0);
    expect(s(5)).toBe(50);
    expect(s(10)).toBe(100);
  });

  it('logScale maps powers of ten evenly', () => {
    const s = logScale(1, 1000, 0, 300);
    expect(s(1)).toBeCloseTo(0);
    expect(s(10)).toBeCloseTo(100);
    expect(s(1000)).toBeCloseTo(300);
  });

  it('linePath builds an M…L… path', () => {
    const d = linePath([[0, 0], [1, 2]], (v) => v * 10, (v) => v * 20);
    expect(d).toBe('M0.00 0.00 L10.00 40.00');
  });

  it('has 8 distinct colours and dash patterns (never colour alone)', () => {
    expect(SERIES_COLORS.length).toBe(8);
    expect(DASH_PATTERNS.length).toBe(8);
    expect(new Set(DASH_PATTERNS).size).toBe(8);
  });
});

describe('run helpers', () => {
  it('durationSeconds is null when missing or negative', () => {
    expect(durationSeconds(null, '2026-11-26T11:20:00Z')).toBeNull();
    expect(durationSeconds('2026-11-26T08:00:00Z', null)).toBeNull();
    expect(durationSeconds('2026-11-26T11:20:00Z', '2026-11-26T08:00:00Z')).toBeNull();
    expect(durationSeconds('2026-11-26T08:00:00Z', '2026-11-26T11:20:00Z')).toBe(3 * 3600 + 20 * 60);
  });

  it('durationParts picks the right unit', () => {
    expect(durationParts(3 * 3600 + 20 * 60)).toEqual({ key: 'hours', h: 3, m: 20, s: 0 });
    expect(durationParts(125)).toEqual({ key: 'minutes', h: 0, m: 2, s: 5 });
    expect(durationParts(45)).toEqual({ key: 'seconds', h: 0, m: 0, s: 45 });
    expect(durationParts(null)).toBeNull();
  });

  it('costParts tolerates a missing cost', () => {
    expect(costParts(null)).toEqual({ amount: null, currency: null, gpuHours: null });
    expect(costParts({ amount: 6.4, currency: 'CNY', gpu_hours: 1.25 })).toEqual({ amount: 6.4, currency: 'CNY', gpuHours: 1.25 });
  });

  it('metricUnion is the sorted union of metric names', () => {
    const runs = [{ metrics: { b: 1, a: 2 } }, { metrics: { c: 3, a: 4 } }] as unknown as RunSummary[];
    expect(metricUnion(runs)).toEqual(['a', 'b', 'c']);
  });

  it('curveMetricUnion keeps first-seen order', () => {
    expect(curveMetricUnion([{ metrics: ['loss', 'acc'] }, { metrics: ['acc', 'mae'] }])).toEqual(['loss', 'acc', 'mae']);
  });

  it('splitsForMetric lists the splits of a metric', () => {
    const series = [
      { name: 'rel_l2', split: 'test' },
      { name: 'rel_l2', split: 'val' },
      { name: 'speedup', split: null },
    ] as CurveSeries[];
    expect(splitsForMetric(series, 'rel_l2')).toEqual(['test', 'val']);
    expect(splitsForMetric(series, 'speedup')).toEqual([]);
  });

  it('seedsLabel shows a single seed plainly and named seeds as key=value', () => {
    expect(seedsLabel({ seed: 7 })).toBe('7');
    expect(seedsLabel({ torch: 1, numpy: 1 })).toBe('torch=1 numpy=1');
    expect(seedsLabel({})).toBeNull();
  });
});
