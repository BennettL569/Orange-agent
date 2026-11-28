import { useMemo } from 'react';
import { createIntl, useIntl, type IntlShape } from 'react-intl';

type NumberOptions = Parameters<IntlShape['formatNumber']>[1];
type DateOptions = Parameters<IntlShape['formatDate']>[1];

export type MessageValues = Record<string, string | number | boolean | Date | null | undefined>;

const GENERIC_LEAVES = new Set(['name', 'label', 'title', 'short']);

/**
 * Readable fallback for a missing message: the most specific key segment, humanized.
 * `points.status.below_bar` → "Below bar"; `points.dimension.N.name` → "N".
 */
export function humanizeKey(key: string): string {
  const parts = key.split('.');
  let leaf = parts[parts.length - 1] ?? key;
  if (GENERIC_LEAVES.has(leaf) && parts.length > 1) leaf = parts[parts.length - 2] ?? leaf;
  const words = leaf.replace(/[_-]+/g, ' ').trim();
  if (!words) return key;
  // Keep short all-caps codes (N, CCF-A) as they are.
  if (/^[A-Z0-9 ]+$/.test(words)) return words;
  return words.charAt(0).toUpperCase() + words.slice(1);
}

export interface Translator {
  /** Format a message (web.* keys always exist; see i18n tests). */
  t: (id: string, values?: MessageValues) => string;
  /**
   * Domain label with fallback: the first key that exists (domain key first, then an optional
   * `web.*` fallback), otherwise the humanized first key.
   */
  label: (id: string | readonly string[], values?: MessageValues) => string;
  /** Label of an agent role (`explorer`, or a sub-role such as `explorer.gap`). */
  roleLabel: (role: string) => string;
  has: (id: string) => boolean;
  /**
   * Format `id` with `values`, or `null` when the key is missing or formatting fails (e.g. a
   * placeholder without a value). Used for messages built from server data.
   */
  tryT: (id: string, values?: MessageValues) => string | null;
  locale: string;
  formatNumber: (value: number, opts?: NumberOptions) => string;
  formatMoney: (value: number, currency: string) => string;
  /** 0–100 composite score as shown everywhere (whole points, like the reports); `—` when unscored. */
  formatScore: (value: number | null | undefined) => string;
  formatDate: (value: string | number | Date, opts?: DateOptions) => string;
}

export function useT(): Translator {
  const intl = useIntl();
  return useMemo(() => {
    const has = (id: string) => Object.prototype.hasOwnProperty.call(intl.messages, id);
    const t = (id: string, values?: MessageValues) => intl.formatMessage({ id }, values as never);
    // A second formatter whose errors we can observe per call (the provider's onError is global).
    let failed = false;
    const strict = createIntl({
      locale: intl.locale,
      defaultLocale: intl.defaultLocale,
      messages: intl.messages,
      onError: () => {
        failed = true;
      },
    });
    const tryT = (id: string, values?: MessageValues) => {
      if (!has(id)) return null;
      failed = false;
      const out = strict.formatMessage({ id }, values as never);
      return failed ? null : out;
    };
    const label = (id: string | readonly string[], values?: MessageValues) => {
      const ids: readonly string[] = typeof id === 'string' ? [id] : id;
      for (const key of ids) if (has(key)) return t(key, values);
      return humanizeKey(ids[0] ?? '');
    };
    const roleLabel = (role: string) => {
      const key = `models.role.${role}.name`;
      if (has(key)) return t(key);
      // Sub-roles (explorer.gap …) have web-specific labels.
      const sub = `web.role.${role}`;
      if (has(sub)) return t(sub);
      const [base, ...rest] = role.split('.');
      const baseKey = `models.role.${base}.name`;
      const baseText = has(baseKey) ? t(baseKey) : humanizeKey(base ?? role);
      return rest.length ? `${baseText} · ${humanizeKey(rest.join('_'))}` : baseText;
    };
    return {
      t,
      has,
      tryT,
      label,
      roleLabel,
      locale: intl.locale,
      formatNumber: (value, opts) => intl.formatNumber(value, opts),
      formatScore: (value) =>
        typeof value === 'number' && Number.isFinite(value) ? intl.formatNumber(value, { maximumFractionDigits: 0 }) : '—',
      formatMoney: (value, currency) =>
        intl.formatNumber(value, { style: 'currency', currency, maximumFractionDigits: 2, minimumFractionDigits: 2 }),
      formatDate: (value, opts) =>
        intl.formatDate(value, opts ?? { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' }),
    };
  }, [intl]);
}
