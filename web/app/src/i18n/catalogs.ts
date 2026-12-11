/**
 * Message catalogs, bundled at build time from `content/locales/<locale>/<file>.json`
 * (ARCHITECTURE.md §8). A file named `<ns>.json` or `<ns>.<part>.json` contributes keys of
 * namespace `<ns>`; all files of a locale are merged into one flat key → ICU message map.
 */
import { pseudoLocalize } from './pseudo';

export const SUPPORTED_LOCALES = ['en', 'zh-CN'] as const;
/** The saveable UI locales (workspace / app config). */
export type Locale = (typeof SUPPORTED_LOCALES)[number];
/** The runtime display locale: a saveable locale or the pseudo-locale `en-XA` (never saved). */
export type RuntimeLocale = Locale | 'en-XA';
export const SOURCE_LOCALE: Locale = 'en';

/**
 * The pseudo-locale exists only when the build/dev server was started with `VITE_ORANGE_PSEUDO=1`.
 * Vite folds this to a constant, so in a production build (no flag) every `en-XA` branch below is
 * dead code and the pseudo-localizer is tree-shaken out.
 */
const PSEUDO = import.meta.env.VITE_ORANGE_PSEUDO === '1';

type Catalog = Record<string, string>;

const modules = import.meta.glob<Catalog>('@locales/*/*.json', { eager: true, import: 'default' });

const FILE_RE = /([^/\\]+)[/\\]([a-z][a-z0-9_-]*)(?:\.[a-z0-9_-]+)?\.json$/;

/** Merge raw `{path: catalog}` modules into `{locale: {key: message}}`; keys outside their namespace are skipped. */
export function mergeCatalogs(files: Record<string, Catalog>): Record<string, Catalog> {
  const out: Record<string, Catalog> = {};
  for (const path of Object.keys(files).sort()) {
    const match = FILE_RE.exec(path);
    if (!match) continue;
    const [, locale, ns] = match as unknown as [string, string, string];
    const target = (out[locale] ??= {});
    for (const [key, value] of Object.entries(files[path] ?? {})) {
      if (typeof value === 'string' && key.startsWith(`${ns}.`)) target[key] = value;
    }
  }
  return out;
}

export const catalogs: Record<string, Catalog> = mergeCatalogs(modules);

/** Memoized pseudo-localization of the English source (only built when `en-XA` is first requested). */
let pseudoCache: Catalog | null = null;

/** Messages for `locale` with the source locale underneath (missing translations fall back to English). */
export function messagesFor(locale: RuntimeLocale): Catalog {
  const source = catalogs[SOURCE_LOCALE] ?? {};
  if (locale === SOURCE_LOCALE) return source;
  if (PSEUDO && locale === 'en-XA') {
    if (!pseudoCache) {
      pseudoCache = Object.fromEntries(Object.entries(source).map(([key, value]) => [key, pseudoLocalize(value)]));
    }
    return pseudoCache;
  }
  return { ...source, ...(catalogs[locale] ?? {}) };
}

/** Map any BCP-47-ish tag to a supported UI locale (`zh`, `zh_CN`, `zh-Hans`… → `zh-CN`; else `en`). */
export function normalizeLocale(tag: string | null | undefined): Locale {
  if (!tag) return SOURCE_LOCALE;
  const lang = tag.trim().replace('_', '-').split('-')[0]?.toLowerCase();
  return lang === 'zh' ? 'zh-CN' : 'en';
}

export function isSupportedLocale(value: unknown): value is RuntimeLocale {
  if (typeof value !== 'string') return false;
  if (PSEUDO && value === 'en-XA') return true;
  return (SUPPORTED_LOCALES as readonly string[]).includes(value);
}
