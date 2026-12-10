import type { Translator } from '../i18n/useT';

const UNITS = ['B', 'KB', 'MB', 'GB', 'TB'] as const;

/** Human-readable size (1024-based, one decimal from KB on): `512 B`, `1.5 MB`. */
export function formatBytes(tr: Pick<Translator, 'formatNumber'>, bytes: number | null | undefined): string {
  if (typeof bytes !== 'number' || !Number.isFinite(bytes) || bytes < 0) return '—';
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < UNITS.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${tr.formatNumber(value, { maximumFractionDigits: unit === 0 ? 0 : 1 })} ${UNITS[unit]}`;
}

/** The first 12 hex digits of a SHA-256 (the full value goes into a `title`). */
export const shortSha = (sha: string | null | undefined) => (sha ? sha.slice(0, 12) : '—');
