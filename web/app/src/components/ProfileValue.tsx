/** The values of a venue profile, in the words of the form. Profile files are data: plain text, or a link for a web address. */
import type { ReactNode } from 'react';
import { useT } from '../i18n/useT';
import { isObj, list, obj, text, type Obj } from '../lib/profileForm';
import { fieldLabel } from '../lib/profileLabels';
import { SafeLink } from './SafeLink';

/** Values that are codes: field → prefix of their message keys (with the dot). */
const CODES: Record<string, string> = {
  venue_type: 'web.venues.venue_type.',
  discipline: 'web.venues.discipline.',
  article_types: 'web.venues.article_type.',
  disclosure_placement: 'web.venues.placement.',
  default_confidence: 'venues.confidence.',
  counts: 'venues.page_count.',
  author_names: 'venues.author_names.',
};

/** Inside a group, names that differ from the form's field names. */
const RENAMED: Record<string, string> = {
  'length.counts': 'length_counts',
  'length.notes': 'length_notes',
  'scope.url': 'scope_url',
  'evidence_bar.notes': 'bar_notes',
  'acceptance_rate.value': 'rate',
  'acceptance_rate.source': 'warning_source',
  'apc.amount': 'apc_amount',
  'apc.notes': 'apc_notes',
  'ai_policy.summary': 'ai_summary',
  'ai_policy.url': 'warning_source',
  'ai_policy.disclosure_placement': 'placement',
  'warnings.code': 'warning_code',
  'warnings.note': 'warning_note',
  'warnings.source': 'warning_source',
};

const blank = (v: unknown) => v === null || v === undefined || v === '' || (typeof v === 'object' && Object.keys(v).length === 0);

/** Any value as plain text: what a field without a label of its own is shown as. */
function raw(value: unknown): string {
  if (Array.isArray(value)) return value.map(raw).join(isObj(value[0]) ? '\n' : ', ');
  if (isObj(value))
    return Object.entries(value)
      .filter(([, v]) => !blank(v))
      .map(([k, v]) => `${k}: ${raw(v)}`)
      .join('; ');
  return String(value);
}

/** Whether there is anything to say: an evidence bar of zeros and "no experiment" sets no bar. */
export function says(key: string, value: unknown): boolean {
  if (key !== 'evidence_bar') return !blank(value);
  return Object.entries(obj(value)).some(([k, v]) => !blank(v) && !idle(k, v));
}

const idle = (key: string, value: unknown) =>
  ((key === 'N_min' || key === 'S_min') && Number(value) === 0) || (key === 'requires_experiment' && value === false);

export function ProfileValue({ field, value, source }: { field: string; value: unknown; source?: Obj }) {
  const { t, label, tryT, formatNumber, locale } = useT();
  const inChinese = locale.startsWith('zh');
  const localized = (v: unknown) => {
    const o = obj(v);
    return text((inChinese && o.zh) || o.en || o.zh || v);
  };
  const code = (kind: string, v: unknown) => tryT(`${CODES[kind]}${String(v)}`) ?? String(v);
  const line = (name: string, content: ReactNode, key: string = name) => (
    <div key={key}>
      <span className="muted">
        {name}
        {t('web.venues.colon')}
      </span>
      {content}
    </div>
  );
  const plain = (key: string, v: unknown): ReactNode => {
    if (typeof v === 'boolean') return t(v ? 'common.yes' : 'common.no');
    if (key in CODES) return list(Array.isArray(v) ? v : [v]).map((x) => code(key, x)).join(', ');
    if (typeof v === 'string' && /^https?:\/\//i.test(v)) return <SafeLink href={v} />;
    return raw(v);
  };
  /** One line for each set value of a group. */
  const group = (of: string, entries: Obj) =>
    Object.entries(entries).flatMap(([key, v]) => {
      if (blank(v) || (of === 'evidence_bar' && idle(key, v))) return [];
      // the source line below shows these
      if (of === 'acceptance_rate' && key === 'source' && v === source?.source_url) return [];
      if (of === 'ai_policy' && source && (key === 'retrieved_at' || key === 'expires_at' || (key === 'url' && v === source.source_url))) return [];
      if (of === 'weights') return [line(label(`points.dimension.${key}`), String(v), key)];
      const name = fieldLabel(tryT, RENAMED[`${of}.${key}`] ?? key);
      if (key === 'summary' && of === 'scope') return [line(name, localized(v), key)];
      if (key === 'topic_distribution') {
        const found = obj(v);
        const shares = list(found.topics).map((x) => `${text(obj(x).name)} ${formatNumber(Number(obj(x).share), { style: 'percent' })}`);
        return [line(name, `${text(found.from_year)}–${text(found.to_year)} · ${shares.join(', ')}`, key)];
      }
      if (of === 'acceptance_rate' && key === 'value')
        return [line(name, `${formatNumber(Number(v), { style: 'percent', maximumFractionDigits: 2 })} (${String(v)})`, key)];
      const known = tryT(`web.venues.field.${RENAMED[`${of}.${key}`] ?? key}`) !== null;
      return [line(name, known ? plain(key, v) : raw(v), key)];
    });

  if (field.startsWith('systems.')) {
    const rank = obj(value);
    const tier = tryT(`venues.tier.${text(rank.tier)}`) ?? text(rank.tier);
    return <>{rank.edition ? `${tier} (${text(rank.edition)})` : tier}</>;
  }
  if (field === 'disclaimer') return <>{localized(value)}</>;
  if (field === 'review_criteria')
    return (
      <>
        {list(value).map((x, i) => {
          const item = obj(x);
          return (
            <div key={i}>
              {line(localized(item.name), `${fieldLabel(tryT, 'weight')} ${text(item.weight)}`, 'name')}
              {!blank(item.description) && <div className="muted pl-3">{text(item.description)}</div>}
            </div>
          );
        })}
      </>
    );
  if (field === 'warnings')
    return (
      <>
        {list(value).map((x, i) => (
          <div key={i}>{group('warnings', obj(x))}</div>
        ))}
      </>
    );
  if (['scope', 'length', 'evidence_bar', 'weights', 'acceptance_rate', 'apc', 'ai_policy'].includes(field) && isObj(value))
    return <>{group(field, value)}</>;
  return <>{plain(field, value)}</>;
}
