/**
 * Pure helpers for run lists and the run page: duration and cost formatting, metric unions, series
 * labels. Kept framework-free so they can be unit-tested; the components localize the parts.
 */
import type { CurveSeries, RunCost, RunHardware, RunSummary } from '@orange/sdk';

type T = (id: string, values?: Record<string, string | number>) => string;

/** Seconds between start and end, or `null` when either is missing or the span is negative. */
export function durationSeconds(startedAt?: string | null, endedAt?: string | null): number | null {
  if (!startedAt || !endedAt) return null;
  const start = Date.parse(startedAt);
  const end = Date.parse(endedAt);
  if (!Number.isFinite(start) || !Number.isFinite(end)) return null;
  const seconds = (end - start) / 1000;
  return seconds < 0 ? null : seconds;
}

/** The parts of a duration for localization (`h`/`m`/`s`), or null when unknown. */
export function durationParts(seconds: number | null): { key: 'hours' | 'minutes' | 'seconds'; h: number; m: number; s: number } | null {
  if (seconds === null) return null;
  const total = Math.round(seconds);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  if (h > 0) return { key: 'hours', h, m, s };
  if (m > 0) return { key: 'minutes', h, m, s };
  return { key: 'seconds', h, m, s };
}

/** The displayable parts of a run cost (any may be absent). */
export function costParts(cost?: RunCost | null): { amount: number | null; currency: string | null; gpuHours: number | null } {
  return {
    amount: typeof cost?.amount === 'number' ? cost.amount : null,
    currency: cost?.currency ?? null,
    gpuHours: typeof cost?.gpu_hours === 'number' ? cost.gpu_hours : null,
  };
}

/** Union of the metric names of the given runs, sorted (the compare table's rows). */
export function metricUnion(runs: RunSummary[]): string[] {
  return [...new Set(runs.flatMap((r) => Object.keys(r.metrics ?? {})))].sort();
}

/** Union of the curve metric names across runs, in first-seen order. */
export function curveMetricUnion(curves: { metrics: string[] }[]): string[] {
  const out: string[] = [];
  for (const c of curves) for (const m of c.metrics) if (!out.includes(m)) out.push(m);
  return out;
}

/** The splits present for a metric across the given series (sorted; empty when none has a split). */
export function splitsForMetric(series: CurveSeries[], metric: string): string[] {
  return [...new Set(series.filter((s) => s.name === metric && s.split).map((s) => s.split as string))].sort();
}

/** A series' legend label: `R0003` or `R0003 (seed 7)` (the component localizes the seed form). */
export function seriesLegend(runId: string, series: CurveSeries): { id: string; seed: number | null; split: string | null } {
  return { id: runId, seed: series.seed ?? null, split: series.split ?? null };
}

/** Seeds of a run as a short string (`1`, `torch=1 numpy=1`), or null when none. */
export function seedsLabel(seeds: Record<string, number> | undefined): string | null {
  const entries = Object.entries(seeds ?? {});
  if (entries.length === 0) return null;
  if (entries.length === 1 && entries[0]![0] === 'seed') return String(entries[0]![1]);
  return entries.map(([k, v]) => `${k}=${v}`).join(' ');
}

/** A localized one-line hardware summary (OS · CPU · cores · memory · GPUs); empty when unknown. */
export function hardwareSummary(t: T, hw: RunHardware | null | undefined): string {
  if (!hw) return '';
  const parts = [
    hw.os,
    hw.cpu,
    hw.cpus != null ? t('web.run.hardware.cpus', { count: hw.cpus }) : null,
    hw.memory_gb != null ? t('web.run.hardware.memory_gb', { gb: hw.memory_gb }) : null,
    ...(hw.gpus ?? []).map((g) => g.name),
  ].filter(Boolean);
  return parts.join(' · ');
}

/** A localized cost line (`amount currency · hours GPU-h`, or just one of them); `unknown` when none. */
export function costText(t: T, formatNumber: (v: number) => string, cost: RunCost | null | undefined, unknown: string): string {
  const { amount, currency, gpuHours } = costParts(cost);
  if (amount != null && gpuHours != null) return t('web.runs.cost.gpu_hours', { amount: formatNumber(amount), currency: currency ?? '', hours: formatNumber(gpuHours) });
  if (amount != null) return t('web.runs.cost.amount_only', { amount: formatNumber(amount), currency: currency ?? '' });
  if (gpuHours != null) return t('web.runs.cost.gpu_only', { hours: formatNumber(gpuHours) });
  return unknown;
}
