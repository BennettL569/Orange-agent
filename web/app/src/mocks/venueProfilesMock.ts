/** `/venues/profiles…` and `/venues/profile-files…` of the mock backend. */
import type { OwnProfileDetail, ProfileUsage, VenuesResponse } from '@orange/sdk';

type Doc = Record<string, unknown>;

export interface MockOwnProfiles {
  /** id → document of the own profiles. */
  docs: Map<string, { layer: 'user' | 'workspace'; doc: Doc; revision: number }>;
  /** Field errors the next save answers with. */
  nextErrors: { field: string; code: string; message: string }[] | null;
  usage: Partial<ProfileUsage>;
  /** Candidates of the next OpenAlex draft by name. */
  candidates: { openalex_id: string; name: string }[];
  fileText: string;
  /** Layers holding the id of the broken file: saving it needs `replace`. */
  fileCollision: string[] | null;
  /** Layers holding the id of an imported file: importing it needs `replace`. */
  importCollision: string[] | null;
  /** Fields a profile has no source for. */
  unconfirmed: string[];
}

export const newOwnProfiles = (): MockOwnProfiles => ({
  docs: new Map(),
  nextErrors: null,
  usage: {},
  candidates: [
    { openalex_id: 'S1', name: 'Journal of Things' },
    { openalex_id: 'S2', name: 'Journal of Other Things' },
  ],
  fileText: 'id: [\n',
  fileCollision: null,
  importCollision: null,
  unconfirmed: [],
});

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'content-type': 'application/json' } });
const error = (status: number, code: string, details: Record<string, unknown> = {}) => json({ error: { code, message: code, details } }, status);

const BUILTIN = new Set(['venue/neurips']);

export function venueProfilesRoute(
  own: MockOwnProfiles,
  venues: VenuesResponse,
  path: string,
  method: string,
  query: URLSearchParams,
  body: unknown,
): Response | null {
  const usage = (): ProfileUsage => ({ targets: [], points: [], papers: [], verdicts: 0, unchecked: [], falls_back_to: null, ...own.usage });
  const detail = (id: string, extra: Partial<OwnProfileDetail> = {}, status = 200): Response => {
    const found = own.docs.get(id);
    const builtin = venues.profiles.find((p) => p.id === id);
    if (!found && !builtin) return error(404, 'venues.not_found', { id });
    const doc = found?.doc ?? { id, kind: id.split('/')[0], name: { en: builtin!.name }, scope: { summary: { en: 'Built in.' } } };
    const name = (doc.name ?? {}) as { en?: string; zh?: string };
    const layer = found?.layer ?? 'builtin';
    return json(
      {
        summary: { id, name: name.en ?? name.zh ?? id, kind: id.split('/')[0] as 'venue' | 'tier', profile_version: '2026.12.0', editable: !!found },
        profile: doc,
        layer,
        layers: [{ layer, profile_version: '2026.12.0', file: found ? `${id.replace('/', '-')}.yaml` : null }],
        file: found ? `${id.replace('/', '-')}.yaml` : null,
        revision: found ? `r${found.revision}` : null,
        shared_file: false,
        has_comments: false,
        expiry: {},
        unconfirmed_fields: own.unconfirmed,
        stale_fields: [],
        usage: usage(),
        ...extra,
      } satisfies OwnProfileDetail,
      status,
    );
  };
  const list = () => {
    venues.profiles = [
      ...venues.profiles.filter((p) => !p.editable),
      ...[...own.docs].map(([id, v]) => {
        const name = (v.doc.name ?? {}) as { en?: string; zh?: string };
        return { id, name: name.en ?? name.zh ?? id, kind: id.split('/')[0] as 'venue' | 'tier', layer: v.layer, editable: true };
      }),
    ];
  };

  let m = path.match(/^\/venues\/profile-files\/(user|workspace)\/([^/]+)$/);
  if (m) {
    const file = decodeURIComponent(m[2]!);
    const broken = (venues.broken ?? []).find((b) => b.file === file);
    if (method === 'GET') return json({ yaml: own.fileText, revision: 'f1', errors: broken?.errors ?? [], usage: {} });
    if (method === 'PUT') {
      const text = (body as { yaml: string }).yaml;
      if (text.includes('[')) return error(422, 'venues.profile_invalid', { errors: [{ field: '', code: 'yaml_syntax', message: 'The YAML cannot be read.' }] });
      if (own.fileCollision && !(body as { replace?: boolean }).replace) return error(409, 'venues.profile_collision', { id: 'venue/neurips', layers: own.fileCollision });
      own.fileText = text;
    }
    venues.broken = (venues.broken ?? []).filter((b) => b.file !== file);
    return json({ yaml: own.fileText, revision: 'f2', errors: [] });
  }
  if (path === '/venues/profiles/draft' && method === 'POST') {
    const b = body as { from: string; kind?: string; name?: string; source_id?: string; openalex_id?: string };
    if (b.from === 'openalex' && !b.openalex_id) return json({ profile: null, suggested_id: null, candidates: own.candidates });
    const kind = b.kind ?? (b.source_id?.includes('/') ? b.source_id.split('/')[0]! : 'venue');
    const slug = (b.name ?? '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '') || 'own-1';
    const base = b.source_id ? (own.docs.get(b.source_id)?.doc ?? {}) : {};
    const profile: Doc = {
      kind,
      name: { en: b.openalex_id ? 'Journal of Things' : b.name },
      venue_type: 'journal',
      discipline: 'general',
      scope: { summary: { en: '' }, topics: [] },
      ...base,
      id: `${kind}/${b.openalex_id ? 'journal-of-things' : slug}`,
    };
    return json({ profile, suggested_id: profile.id, candidates: [] });
  }
  if (path === '/venues/profiles/import' && method === 'POST') {
    const b = body as { yaml: string; layer: 'user' | 'workspace'; id?: string; replace?: boolean };
    const id = b.id ?? /id:\s*(\S+)/.exec(b.yaml)?.[1] ?? 'venue/imported';
    if (own.importCollision && !b.replace) return error(409, 'venues.profile_collision', { id, layers: own.importCollision });
    own.docs.set(id, { layer: b.layer, revision: 1, doc: { id, name: { en: 'Imported' } } });
    list();
    return detail(id, { dropped_statements: ['scope'] }, 201);
  }
  m = path.match(/^\/venues\/profiles\/(venue|tier)\/([^/]+?)(\/export)?$/);
  if (!m) return null;
  const id = `${m[1]}/${m[2]}`;
  if (m[3]) return json({ filename: `${m[1]}-${m[2]}.yaml`, yaml: `id: ${id}\n` });
  if (method === 'GET') return detail(id);
  if (method === 'DELETE') {
    const u = usage();
    if (query.get('force') !== 'true' && u.targets.length + u.points.length + u.papers.length > 0) return error(409, 'venues.profile_in_use', { usage: u });
    own.docs.delete(id);
    list();
    return json({ deleted: { id }, usage: u });
  }
  const b = body as { layer: 'user' | 'workspace'; profile: Doc; expected_revision?: string; replace?: boolean };
  if (own.nextErrors) {
    const errors = own.nextErrors;
    own.nextErrors = null;
    return error(422, 'venues.profile_invalid', { errors });
  }
  const found = own.docs.get(id);
  if (b.expected_revision && b.expected_revision !== `r${found?.revision}`) return error(409, 'venues.profile_conflict', { id, reason: 'changed' });
  if (!b.expected_revision && (found || BUILTIN.has(id)) && !b.replace) return error(409, 'venues.profile_collision', { id, layers: [found?.layer ?? 'builtin'] });
  own.docs.set(id, { layer: b.layer, doc: b.profile, revision: (found?.revision ?? 0) + 1 });
  list();
  return detail(id, { changed: true }, found ? 200 : 201);
}
