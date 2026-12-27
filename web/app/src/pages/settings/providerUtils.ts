import { isApiError, type ConnectionTestResult, type ProviderInfo } from '@orange/sdk';

/**
 * Built-in preset ids and reserved ids (`local`) that an auto-generated relay id must never collide
 * with, even before every preset appears in `GET /providers`.
 */
export const BUILTIN_PRESET_IDS: ReadonlySet<string> = new Set([
  'openai',
  'anthropic',
  'google',
  'deepseek',
  'moonshot',
  'dashscope',
  'zai',
  'minimax',
  'volcengine',
  'siliconflow',
  'openrouter',
  'xai',
  'mistral',
  'ollama',
  'vllm',
  'lmstudio',
  'local',
]);

/** Common two-label public suffixes so `api.foo-bar.com.cn` extracts `foo-bar`, not `com`. */
const TWO_PART_TLDS = new Set([
  'com.cn',
  'net.cn',
  'org.cn',
  'edu.cn',
  'gov.cn',
  'ac.cn',
  'co.uk',
  'org.uk',
  'ac.uk',
  'co.jp',
  'ne.jp',
  'or.jp',
  'ac.jp',
  'com.hk',
  'com.tw',
  'com.sg',
  'com.au',
]);

const GENERIC_SUBDOMAINS = new Set(['api', 'www']);

/** True for third-party relays (`custom: true`) and configured non-preset endpoints (e.g. self-hosted). */
export function isCustomProvider(p: ProviderInfo): boolean {
  return Boolean(p.custom) || (p.configured && !p.preset);
}

/** True for models that accept chat completions (embedding / reranking models do not). */
export function isChatModel(m: { type?: string | null }): boolean {
  return m.type !== 'embedding' && m.type !== 'reranking';
}

/** Lowercase ASCII slug matching `^[a-z0-9][a-z0-9_-]{0,55}$`, or `""` when no usable ASCII exists. */
export function slugifyProviderId(raw: string): string {
  const slug = raw
    .toLowerCase()
    .replace(/[^a-z0-9_-]+/g, '-')
    .replace(/-{2,}/g, '-')
    .replace(/^[-_]+|[-_]+$/g, '');
  if (!slug || !/^[a-z0-9]/.test(slug)) return '';
  return slug.slice(0, 56).replace(/[-_]+$/, '');
}

/** Lowercase hostname of a URL (or bare host/path), or `null` when unparseable. */
export function hostOfUrl(raw: string | null | undefined): string | null {
  const trimmed = (raw ?? '').trim();
  if (!trimmed) return null;
  const candidate = /^[a-z][a-z0-9+.-]*:\/\//i.test(trimmed) ? trimmed : `https://${trimmed}`;
  try {
    const host = new URL(candidate).hostname.toLowerCase().replace(/^\[|\]$/g, '');
    return host || null;
  } catch {
    return null;
  }
}

/** Make a readable id from a URL's host (`https://api.foo-bar.com/v1` → `foo-bar`). */
export function idFromHost(rawUrl: string): string {
  const host = hostOfUrl(rawUrl);
  if (!host) return '';
  if (/^\d+(?:\.\d+){3}$/.test(host)) return slugifyProviderId(host.replace(/\./g, '-'));
  const parts = host.split('.').filter(Boolean);
  if (parts.length === 0) return '';
  if (parts.length >= 3 && TWO_PART_TLDS.has(`${parts[parts.length - 2]}.${parts[parts.length - 1]}`)) {
    parts.splice(-2, 2);
  } else if (parts.length >= 2) {
    parts.pop();
  }
  while (parts.length > 1 && GENERIC_SUBDOMAINS.has(parts[0]!)) {
    parts.shift();
  }
  return slugifyProviderId(parts.join('-'));
}

/** Every id that an auto-generated relay id must avoid (existing providers, presets, `local`). */
export function collectTakenProviderIds(providers: readonly ProviderInfo[]): Set<string> {
  const taken = new Set<string>(BUILTIN_PRESET_IDS);
  for (const p of providers) {
    taken.add(p.id.toLowerCase());
    if (p.preset) taken.add(p.preset.toLowerCase());
  }
  return taken;
}

/**
 * Derive a unique provider id from `name` (ASCII letters/digits/`-`/`_`), falling back to the host
 * of `baseUrl` when `name` has no usable ASCII (e.g. Chinese). Collisions receive `-2`, `-3`, ….
 */
export function deriveProviderId(name: string, baseUrl: string, taken: ReadonlySet<string>): string {
  const base = slugifyProviderId(name) || idFromHost(baseUrl);
  if (!base) return '';
  if (!taken.has(base)) return base;
  for (let n = 2; n < 10_000; n += 1) {
    const suffix = `-${n}`;
    const candidate = `${base.slice(0, 64 - suffix.length)}${suffix}`;
    if (!taken.has(candidate)) return candidate;
  }
  return `${base.slice(0, 58)}-next`;
}

/** True when the server refused the provider id itself (open Advanced and show at the ID field). */
export function isIdRefusalError(err: unknown): boolean {
  return (
    isApiError(err) &&
    (err.code === 'models.provider_exists' ||
      err.code === 'models.invalid_provider_id' ||
      err.code === 'models.reserved_provider_id')
  );
}

/** Values for the `errors.<code>` text of a failed connection or model test. */
export function testErrorValues(result: ConnectionTestResult): Record<string, string | number> {
  const values: Record<string, string | number> = {};
  if (result.suggested_base_url) values.suggested_base_url = result.suggested_base_url;
  if (result.provider) values.provider = result.provider;
  if (typeof result.status === 'number') values.status = result.status;
  return values;
}

/** Clean decimal text for a multiplier (`0.14`, `1.5`, `0`) without trailing floating-point noise. */
export function formatMultiplierValue(value: number): string {
  if (!Number.isFinite(value)) return '';
  return String(Number(value.toFixed(6)));
}
