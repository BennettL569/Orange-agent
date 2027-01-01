/**
 * The own-venue-profile form works on the profile document itself (what the YAML file holds), so fields it
 * does not show survive a save. Only the rating systems are turned into rows while editing.
 */
import type { ProfileDocument } from '@orange/sdk';

export type Obj = Record<string, unknown>;

export const isObj = (v: unknown): v is Obj => typeof v === 'object' && v !== null && !Array.isArray(v);
export const obj = (v: unknown): Obj => (isObj(v) ? v : {});
export const list = (v: unknown): unknown[] => (Array.isArray(v) ? v : []);
export const text = (v: unknown): string => (typeof v === 'string' || typeof v === 'number' ? String(v) : '');

export function getPath(doc: unknown, path: string): unknown {
  return path.split('.').reduce<unknown>((at, key) => (Array.isArray(at) ? at[Number(key)] : obj(at)[key]), doc);
}

/** A copy of `doc` with `path` set (`undefined` removes the key); containers are created as needed. */
export function setPath(doc: Obj, path: string, value: unknown): Obj {
  const step = (at: unknown, keys: string[]): unknown => {
    const [key, ...rest] = keys as [string, ...string[]];
    if (Array.isArray(at)) return at.map((x, i) => (i === Number(key) ? (rest.length ? step(x, rest) : value) : x));
    const out = { ...obj(at) };
    const next = rest.length ? step(out[key], rest) : value;
    if (next === undefined) delete out[key];
    else out[key] = next;
    return out;
  };
  return step(doc, path.split('.')) as Obj;
}

/** Sources are stored under keys with dots (`systems.ccf`), so they are not reached with `setPath`. */
export function setSource(doc: Obj, key: string, entry: Obj | undefined): Obj {
  const sources = { ...obj(doc.field_provenance) };
  if (entry) sources[key] = entry;
  else delete sources[key];
  let out: Obj = { ...doc, field_provenance: sources };
  // the same source also written inside the field would survive the removal
  if (key === 'ai_policy' && isObj(out.ai_policy)) {
    const { url: _u, retrieved_at: _r, expires_at: _e, ...policy } = out.ai_policy;
    out = { ...out, ai_policy: policy };
  }
  if (key === 'acceptance_rate' && isObj(out.acceptance_rate)) {
    const { source: _s, ...rate } = out.acceptance_rate;
    out = { ...out, acceptance_rate: rate };
  }
  return out;
}

/** The source of a field: its `field_provenance` entry, else the one written inside the field. */
export function sourceOf(doc: Obj, key: string): Obj | undefined {
  const entry = obj(doc.field_provenance)[key];
  if (isObj(entry)) return entry;
  const inline = obj(doc[key]);
  const url = key === 'ai_policy' ? inline.url : key === 'acceptance_rate' ? inline.source : undefined;
  return url ? { source_url: url, retrieved_at: inline.retrieved_at, expires_at: inline.expires_at } : undefined;
}

export interface SystemRow {
  id: string;
  tier: string;
  edition: string;
  source?: Obj;
  /** Source and date written inside the rank only; kept there until the source is changed. */
  inline?: Obj;
}

export function toForm(profile: ProfileDocument): Obj {
  const sources = { ...obj(profile.field_provenance) };
  const rows: SystemRow[] = Object.entries(obj(profile.systems)).map(([id, raw]) => {
    const rank = obj(raw);
    const entry = sources[`systems.${id}`];
    delete sources[`systems.${id}`];
    return {
      id,
      tier: text(rank.tier),
      edition: text(rank.edition),
      source: isObj(entry) ? entry : rank.source ? { source_url: rank.source, retrieved_at: rank.retrieved_at } : undefined,
      inline: isObj(entry) || !(rank.source || rank.retrieved_at) ? undefined : { source: rank.source, retrieved_at: rank.retrieved_at },
    };
  });
  return { ...profile, systems: rows, field_provenance: sources };
}

const NUMERIC = /^(evidence_bar\.(N_min|S_min|E_min|min_seeds)|length\.(pages|words)|weights\.\w+|review_criteria\.\d+\.weight|acceptance_rate\.(value|year|submitted|accepted)|apc\.amount)$/;

/** Drop what was left empty and turn typed numbers into numbers (text stays, so the server names the field). */
function clean(value: unknown, path: string): unknown {
  if (value === null || value === undefined) return undefined;
  if (typeof value === 'string') {
    if (!value.trim()) return undefined;
    return NUMERIC.test(path) && Number.isFinite(Number(value)) ? Number(value) : value;
  }
  const at = (key: string) => (path ? `${path}.${key}` : key);
  if (Array.isArray(value)) {
    const out = value.map((x, i) => clean(x, at(String(i)))).filter((x) => x !== undefined);
    return out.length ? out : undefined;
  }
  if (isObj(value)) {
    const out: Obj = {};
    for (const [key, x] of Object.entries(value)) {
      const next = clean(x, at(key));
      if (next !== undefined) out[key] = next;
    }
    return Object.keys(out).length ? out : undefined;
  }
  return value;
}

export function toProfile(form: Obj): ProfileDocument {
  const rows = list(form.systems) as SystemRow[];
  const systems: Obj = {};
  const sources = { ...obj(form.field_provenance) };
  for (const row of rows) {
    if (!row.id.trim() && !row.tier.trim()) continue;
    const id = row.id.trim();
    systems[id] = { tier: row.tier, edition: row.edition, ...row.inline };
    if (row.source && !row.inline) sources[`systems.${id}`] = row.source;
  }
  const lines = (v: unknown) => list(v).map((x) => text(x).trim()).filter(Boolean);
  let doc: Obj = { ...form, systems, field_provenance: sources };
  for (const path of ['languages', 'contribution_types', 'scope.topics', 'length.uncounted_sections']) {
    if (getPath(doc, path) !== undefined) doc = setPath(doc, path, lines(getPath(doc, path)));
  }
  const out = obj(clean(doc, ''));
  out.name ??= {};
  out.scope ??= {};
  return out;
}

/** When a source checked on `checked` expires if no date is given (the schema's rule: AI policy 6 months,
 * conference 12, journal 24; the day is clamped to the end of the month). */
export function defaultExpiry(field: string, venueType: unknown, checked: string): string | null {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(checked);
  if (!m) return null;
  const months = field === 'ai_policy' || field.startsWith('ai_policy.') ? 6 : venueType === 'conference' ? 12 : 24;
  const total = Number(m[2]) - 1 + months;
  const year = Number(m[1]) + Math.floor(total / 12);
  if (year > 9999) return '9999-12-31';
  const month = total % 12;
  const day = Math.min(Number(m[3]), new Date(Date.UTC(year, month + 1, 0)).getUTCDate());
  return `${year}-${String(month + 1).padStart(2, '0')}-${String(day).padStart(2, '0')}`;
}

/** Rows of a rating system that is already listed above: only one of them could be saved. */
export function repeatedRanks(rows: SystemRow[]): number[] {
  const seen = new Set<string>();
  return rows.flatMap((row, i) => {
    if (!row.id.trim() && !row.tier.trim()) return [];
    const id = row.id.trim();
    if (seen.has(id)) return [i];
    seen.add(id);
    return [];
  });
}

/** Fields that hold a rule or a number (each with its own source). */
export const SOURCED_FIELDS = [
  'scope',
  'article_types',
  'contribution_types',
  'length',
  'author_names',
  'languages',
  'template',
  'review_criteria',
  'evidence_bar',
  'weights',
  'acceptance_rate',
  'review_cycle',
  'apc',
  'ai_policy',
  'warnings',
] as const;

const URL_RE = /^https?:\/\/\S+$/;

function isConfirmedSource(entry: Obj | undefined): boolean {
  if (!entry) return false;
  if (entry.own_statement) return Boolean(text(entry.retrieved_at).trim());
  return URL_RE.test(text(entry.source_url).trim()) && Boolean(text(entry.retrieved_at).trim());
}

/** "My own statement, checked today" for every filled field that names no source, plus how many values
 * were left alone because they already carry an incomplete or free-text source. */
export function stateOwnReport(form: Obj, today: string): { doc: Obj; marked: number; leftAlone: number } {
  const own = (): Obj => ({ own_statement: true, retrieved_at: today });
  const filled = toProfile(form);
  let out = form;
  let marked = 0;
  let leftAlone = 0;
  for (const key of SOURCED_FIELDS) {
    if (filled[key] === undefined) continue;
    const src = sourceOf(out, key);
    if (!src) {
      out = setSource(out, key, own());
      marked += 1;
    } else if (!isConfirmedSource(src)) {
      leftAlone += 1;
    }
  }
  const rows = (list(out.systems) as SystemRow[]).map((row) => {
    if (!row.id.trim()) return row;
    if (!row.source) {
      marked += 1;
      return { ...row, source: own(), inline: undefined };
    }
    if (!isConfirmedSource(row.source)) leftAlone += 1;
    return row;
  });
  return { doc: { ...out, systems: rows }, marked, leftAlone };
}

/** "My own statement, checked today" for every filled field that names no source. */
export function stateOwn(form: Obj, today: string): Obj {
  return stateOwnReport(form, today).doc;
}
