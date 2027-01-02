/**
 * Mock of the "Data & figures" endpoints (datasets, data manifest, figures, charts, tables,
 * reproduction packages; routes in orange_server/routes/{datasets,results,repro}.py). Wired into
 * the mock backend's workspace router; keeps its own state and emits `dataset.*` events.
 */
import type {
  ChartRequest,
  Dataset,
  DatasetKind,
  EventDataByType,
  EventType,
  FigureInfo,
  ImportDatasetRequest,
  OrangeEvent,
  RegisterDatasetRequest,
  RegisterFigureRequest,
  ReproRequest,
  ReproResult,
  RunSummary,
  TableInfo,
  TableRequest,
  UpdateDatasetRequest,
} from '@orange/sdk';
import * as rfx from './resultsFixtures';

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const error = (status: number, code: string, message: string, details: Record<string, unknown> = {}) =>
  json({ error: { code, message, details } }, status);
const now = () => new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
const clone = <T,>(v: T): T => structuredClone(v);
const fakeSha = (seed: string) => [...seed.padEnd(8, 'x')].map((c) => c.charCodeAt(0).toString(16).padStart(2, '0')).join('').padEnd(64, '0').slice(0, 64);
const NAME_RE = /^[a-z0-9][a-z0-9_-]{0,63}$/;
const META = ['name', 'source', 'license', 'version', 'description', 'citation'] as const;
const UNKNOWN_LICENSES = new Set(['', 'unknown', 'n/a', 'none', '?']);

type Emit = <T extends EventType>(type: T, subject: string | null, data: EventDataByType[T], actor?: OrangeEvent['actor']) => OrangeEvent;

export interface ResultsMockDeps {
  emit: Emit;
  /** The mock's imported runs (marks change in tests). */
  runs: () => RunSummary[];
  /** Paper ids of the mock. */
  paperIds: () => string[];
  wsId: string;
}

export function createResultsMock(deps: ResultsMockDeps) {
  const state = {
    datasets: clone(rfx.datasets),
    manifest: clone(rfx.manifest),
    runsDataDiffers: [...rfx.runsDataDiffers],
    figures: clone(rfx.figures),
    tables: clone(rfx.tables),
    repro: [] as string[],
  };
  const USER = { kind: 'user', id: 'web' } as const;

  const slugify = (name: string) =>
    name
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '') || 'dataset';
  const nextDatasetId = () => {
    const max = state.datasets.reduce((m, d) => Math.max(m, Number(d.id.slice(1)) || 0), 0);
    return `D${String(max + 1).padStart(4, '0')}`;
  };
  const findDataset = (raw: string) => state.datasets.find((d) => d.id === decodeURIComponent(raw).toUpperCase());
  const notFound = (raw: string) => error(404, 'data.not_found', `There is no dataset ${raw}.`, { dataset: raw });
  /** The manifest is written again after every registry change (like DatasetService). */
  const rewriteManifest = () => {
    const files = state.datasets.reduce((n, d) => n + (d.files_now ?? d.files), 0);
    const bytes = state.datasets.reduce((n, d) => n + (d.bytes_now ?? d.bytes), 0);
    state.manifest = {
      ...state.manifest,
      exists: true,
      sha256: fakeSha(`m${files}${bytes}`),
      files,
      files_on_disk: files,
      bytes_on_disk: bytes,
      stale: false,
      added: [],
      changed: [],
      removed: [],
      unchecked: [],
      counts: { added: 0, changed: 0, removed: 0, unchecked: 0 },
      written: true,
    };
  };
  const metaError = (b: Partial<Record<(typeof META)[number], unknown>>, requireName: boolean) => {
    if (requireName && (typeof b.name !== 'string' || !b.name.trim())) return error(422, 'data.invalid', 'name is required', { field: 'name' });
    return null;
  };
  const newDataset = (path: string, kind: DatasetKind, b: Partial<Record<(typeof META)[number], string>>, imported: boolean): Dataset => {
    const license = (b.license ?? '').trim();
    return {
      id: nextDatasetId(),
      name: (b.name ?? '').trim(),
      slug: slugify(b.name ?? ''),
      kind,
      path,
      source: (b.source ?? '').trim(),
      license,
      license_known: !UNKNOWN_LICENSES.has(license.toLowerCase()),
      version: (b.version ?? '').trim(),
      description: (b.description ?? '').trim(),
      citation: (b.citation ?? '').trim(),
      files: 4,
      bytes: 4_194_304,
      sha256: fakeSha(path),
      imported,
      created_at: now(),
      updated_at: now(),
      revision: 1,
      status: 'ok',
      files_now: 4,
      bytes_now: 4_194_304,
    };
  };

  const runRef = (id: string) => {
    const r = deps.runs().find((x) => x.id === id);
    return { id, mark: r?.mark ?? null, citable: Boolean(r?.citable), exists: Boolean(r) };
  };
  /** The runs a figure / table names, with their current marks (like ResultsService._runs_json). */
  const withRuns = <T extends FigureInfo | TableInfo>(item: T): T => ({ ...item, runs: (item.provenance?.runs ?? []).map(runRef) });
  /** A figure's check follows the marks of its runs: a void or unknown run invalidates it (papers.figures). */
  const figureView = (f: FigureInfo): FigureInfo => {
    const out = withRuns(f);
    const bad = out.runs.find((r) => !r.exists || r.mark === 'void');
    if (!bad || f.status !== 'ok') return out;
    return { ...out, status: 'invalid', problem: { code: 'figure_provenance_invalid', detail: bad.exists ? 'ledger_void_run' : 'ledger_unknown_run' } };
  };
  const citableWith = (metrics: string[], ids: string[] | undefined) =>
    deps.runs().filter((r) => r.citable && (!ids?.length || ids.includes(r.id)) && metrics.some((m) => m in (r.metrics ?? {})));

  const handle = (method: string, sub: string, body: unknown): Response | null => {
    let m: RegExpMatchArray | null;

    // -- datasets -------------------------------------------------------------------------------
    if (sub === '/datasets' && method === 'GET') {
      return json({ items: state.datasets, manifest: state.manifest, runs_data_differs: state.runsDataDiffers });
    }
    if (sub === '/datasets:import' && method === 'POST') {
      const b = (body ?? {}) as ImportDatasetRequest;
      const bad = metaError(b, true);
      if (bad) return bad;
      const path = (b.path ?? '').trim();
      if (!path.startsWith('/') && !path.startsWith('~')) {
        return error(422, 'data.path_invalid', 'not absolute', { path, reason: 'not_absolute' });
      }
      if (path.includes('missing')) return error(422, 'data.path_invalid', 'not found', { path, reason: 'not_found' });
      const kind: DatasetKind = b.kind === 'processed' ? 'processed' : 'raw';
      const base = path.replace(/\/+$/, '').split('/').pop() || 'dataset';
      const ds = newDataset(`data/${kind}/${slugify(base)}`, kind, b, true);
      ds.original_name = base;
      state.datasets.push(ds);
      rewriteManifest();
      deps.emit('dataset.created', ds.id, { display_id: ds.id, slug: ds.slug, name: ds.name, kind, path: ds.path, files: ds.files, bytes: ds.bytes, sha256: ds.sha256, imported: true }, USER);
      const warnings = path.includes('links') ? ['symlink_skipped:latest'] : [];
      return json({ dataset: ds, warnings }, 201);
    }
    if (sub === '/datasets' && method === 'POST') {
      const b = (body ?? {}) as RegisterDatasetRequest;
      const bad = metaError(b, true);
      if (bad) return bad;
      const path = (b.path ?? '').trim().replace(/\/+$/, '');
      const kind = path.startsWith('data/raw/') ? 'raw' : path.startsWith('data/processed/') ? 'processed' : null;
      if (!kind) return error(422, 'data.path_invalid', 'not under data/', { path, reason: 'not_inside_data' });
      const owner = state.datasets.find((d) => path === d.path || path.startsWith(`${d.path}/`) || d.path.startsWith(`${path}/`));
      if (owner) return error(409, 'data.already_registered', 'already registered', { dataset: owner.id, path });
      const ds = newDataset(path, kind, b, false);
      state.datasets.push(ds);
      rewriteManifest();
      deps.emit('dataset.created', ds.id, { display_id: ds.id, slug: ds.slug, name: ds.name, kind, path: ds.path, files: ds.files, bytes: ds.bytes, sha256: ds.sha256, imported: false }, USER);
      return json({ dataset: ds, warnings: [] }, 201);
    }
    if ((m = sub.match(/^\/datasets\/([^/:]+)$/))) {
      const ds = findDataset(m[1]!);
      if (!ds) return notFound(decodeURIComponent(m[1]!));
      if (method === 'GET') return json(ds);
      if (method === 'PATCH') {
        const b = (body ?? {}) as UpdateDatasetRequest;
        if (b.revision !== undefined && b.revision !== ds.revision) {
          return error(409, 'conflict', 'The dataset changed since it was read.', { expected: b.revision, actual: ds.revision });
        }
        if (b.name !== undefined && !b.name.trim()) return error(422, 'data.invalid', 'name is required', { field: 'name' });
        const changed: (typeof META)[number][] = [];
        for (const f of META) {
          const v = b[f];
          if (typeof v === 'string' && v.trim() !== ds[f]) {
            ds[f] = v.trim();
            changed.push(f);
          }
        }
        if (changed.length > 0) {
          ds.license_known = !UNKNOWN_LICENSES.has(ds.license.toLowerCase());
          ds.revision += 1;
          ds.updated_at = now();
          deps.emit('dataset.updated', ds.id, { changed: Object.fromEntries(changed.map((f) => [f, ds[f]])) }, USER);
        }
        return json(ds);
      }
      if (method === 'DELETE') {
        state.datasets = state.datasets.filter((d) => d.id !== ds.id);
        rewriteManifest();
        deps.emit('dataset.removed', ds.id, { path: ds.path }, USER);
        return new Response(null, { status: 204 });
      }
    }
    if ((m = sub.match(/^\/datasets\/([^/:]+)\/rehash$/)) && method === 'POST') {
      const ds = findDataset(m[1]!);
      if (!ds) return notFound(decodeURIComponent(m[1]!));
      const changed = ds.status !== 'ok' && ds.status !== 'unchecked';
      if (ds.status === 'unchecked') ds.status = 'ok'; // read now: same fingerprint
      if (changed) {
        const previous = ds.sha256;
        ds.files = ds.files_now ?? ds.files;
        ds.bytes = ds.bytes_now ?? ds.bytes;
        ds.sha256 = fakeSha(`${ds.path}${ds.revision}`);
        ds.status = 'ok';
        ds.revision += 1;
        ds.updated_at = now();
        rewriteManifest();
        deps.emit('dataset.rehashed', ds.id, { sha256: ds.sha256, files: ds.files, bytes: ds.bytes, previous }, USER);
      }
      return json({ dataset: ds, changed });
    }
    if (sub === '/data/manifest' && method === 'GET') return json(state.manifest);
    if (sub === '/data/manifest' && method === 'POST') {
      rewriteManifest();
      return json(state.manifest);
    }
    if (sub === '/data/manifest:check' && method === 'POST') {
      // the files never hashed on this computer are read: here they all match
      for (const d of state.datasets) if (d.status === 'unchecked') d.status = 'ok';
      state.manifest = { ...state.manifest, unchecked: [], counts: { ...state.manifest.counts, unchecked: 0 }, written: false };
      return json(state.manifest);
    }
    // -- figures and charts ---------------------------------------------------------------------
    if (sub === '/figures' && method === 'GET') return json({ items: state.figures.map(figureView) });
    if ((m = sub.match(/^\/figures\/([^/]+)$/)) && method === 'GET') {
      const f = state.figures.find((x) => x.name === decodeURIComponent(m![1]!));
      if (!f) return error(404, 'results.figure_not_found', 'no figure', { name: m[1] });
      return json({ ...figureView(f), chart_data: rfx.chartData[f.name] ?? null });
    }
    if ((m = sub.match(/^\/figures\/([^/]+)\/preview$/)) && method === 'GET') {
      const svg = '<svg xmlns="http://www.w3.org/2000/svg" width="120" height="60"><rect width="120" height="60" fill="#eee"/></svg>';
      return new Response(svg, { status: 200, headers: { 'Content-Type': 'image/svg+xml' } });
    }
    if ((m = sub.match(/^\/figures\/([^/]+)\/provenance$/)) && method === 'POST') {
      const name = decodeURIComponent(m[1]!);
      const f = state.figures.find((x) => x.name === name);
      if (!f) return error(404, 'results.figure_not_found', 'no figure', { name });
      if (f.chart) return error(409, 'results.figure_exists', 'orange chart', { name, reason: 'orange_chart' });
      const b = (body ?? {}) as RegisterFigureRequest;
      if (f.provenance && !b.overwrite) return error(409, 'results.figure_exists', 'exists', { name, reason: 'exists' });
      if (b.generator === 'code' && !b.script) return error(422, 'results.invalid', 'script', { field: 'script', reason: 'not_found' });
      if (b.generator === 'code' && !(b.runs?.length || b.entries?.length)) {
        return error(422, 'results.invalid', 'no ledger link', { field: 'runs', reason: 'count', limit: 200 });
      }
      f.provenance = {
        schema_version: 1,
        generator: b.generator,
        script: b.generator === 'code' ? (b.script ?? null) : null,
        ...(b.generator === 'code' ? { script_sha256: fakeSha(b.script ?? '') } : {}),
        ledger_entries: b.entries ?? [],
        runs: b.runs ?? [],
        sha256: f.sha256 ?? undefined,
        created_at: now(),
        note: b.note ?? null,
      };
      f.status = 'ok';
      f.problem = null;
      return json(figureView(f));
    }
    if ((m = sub.match(/^\/figures\/([^/]+)\/redraw$/)) && method === 'POST') {
      const name = decodeURIComponent(m[1]!);
      const f = state.figures.find((x) => x.name === name);
      if (!f) return error(404, 'results.figure_not_found', 'no figure', { name });
      if (!f.chart || figureView(f).status !== 'ok') return error(409, 'results.chart_not_redrawn', 'no redraw', { name });
      const { width_mm: width } = (body ?? {}) as { width_mm?: number };
      if (width !== undefined) f.chart = { ...f.chart, width_mm: width };
      f.sha256 = fakeSha(`${name}:${f.chart.width_mm ?? ''}`);
      return json({ ...figureView(f), warnings: [] });
    }
    if (sub === '/charts' && method === 'POST') {
      const b = (body ?? {}) as ChartRequest;
      if (!NAME_RE.test(b.name ?? '')) return error(422, 'results.invalid', 'name', { field: 'name', reason: 'pattern' });
      if (!b.metrics?.length || b.metrics.length > 6) return error(422, 'results.invalid', 'metrics', { field: 'metrics', reason: 'count', limit: 6 });
      const runs = citableWith(b.metrics, b.runs);
      if (runs.length === 0) return error(422, 'results.no_values', 'no values');
      // the fixture's R0002 has rel_l2 for two splits: a split must be chosen
      if (b.metrics.includes('rel_l2') && !b.split && runs.some((r) => r.id === 'R0002')) {
        return error(422, 'results.ambiguous_values', 'several splits', {
          run: 'R0002',
          metric: 'rel_l2',
          splits: ['test', 'val'],
          split_names: 'test, val',
        });
      }
      const fileName = `${b.name}.pdf`;
      const existing = state.figures.find((x) => x.name === fileName);
      if (existing && !(existing.chart && b.overwrite)) {
        return error(409, 'results.figure_exists', 'exists', { name: fileName, reason: existing.chart ? 'exists' : 'not_orange' });
      }
      const ids = runs.map((r) => r.id);
      const fig: FigureInfo = {
        name: fileName,
        path: `results/figures/${fileName}`,
        kind: 'pdf',
        bytes: 12_000,
        sha256: fakeSha(b.name),
        status: 'ok',
        problem: null,
        provenance: { schema_version: 1, generator: 'code', script: 'orange:charts', ledger_entries: ids.map((_, i) => `L${String(i + 10).padStart(4, '0')}`), runs: ids, sha256: fakeSha(b.name), created_at: now(), tool: 'orange-chart' },
        runs: ids.map(runRef),
        chart: { name: b.name, kind: b.kind ?? 'bar', metrics: b.metrics, runs: ids, split: b.split ?? null, x: b.x ?? 'run', title: b.title ?? null, y_label: b.y_label ?? null, width_mm: b.width_mm ?? null },
        preview: true,
        script_changed: null,
      };
      state.figures = [...state.figures.filter((x) => x.name !== fileName), fig].sort((a, x) => a.name.localeCompare(x.name));
      const warnings = runs.flatMap((r) => b.metrics.filter((mt) => !(mt in (r.metrics ?? {}))).map((mt) => `missing:${r.id}:${mt}`));
      return json({ ...fig, warnings }, 201);
    }

    // -- tables ---------------------------------------------------------------------------------
    if (sub === '/tables' && method === 'GET') return json({ items: state.tables.map(withRuns) });
    if ((m = sub.match(/^\/tables\/([^/]+)$/)) && method === 'GET') {
      const name = decodeURIComponent(m[1]!).replace(/\.tex$/, '');
      const tb = state.tables.find((x) => x.name === name);
      if (!tb) return error(404, 'results.table_not_found', 'no table', { name });
      const src = rfx.tableSources[name] ?? { tex: '% generated by Orange\n', csv_text: null };
      return json({ ...withRuns(tb), tex: src.tex, csv_text: src.csv_text });
    }
    if (sub === '/tables' && method === 'POST') {
      const b = (body ?? {}) as TableRequest;
      if (!NAME_RE.test(b.name ?? '')) return error(422, 'results.invalid', 'name', { field: 'name', reason: 'pattern' });
      if (!b.metrics?.length || b.metrics.length > 12) return error(422, 'results.invalid', 'metrics', { field: 'metrics', reason: 'count', limit: 12 });
      if (b.paper && !deps.paperIds().includes(b.paper)) return error(404, 'papers.not_found', `There is no paper ${b.paper}.`, { paper: b.paper });
      const runs = citableWith(b.metrics, b.runs);
      if (runs.length === 0) return error(422, 'results.no_values', 'no values');
      const existing = state.tables.find((x) => x.name === b.name);
      if (existing && !b.overwrite) return error(409, 'results.table_exists', 'exists', { name: b.name, reason: 'exists' });
      const ids = runs.map((r) => r.id);
      const tb: TableInfo = {
        name: b.name,
        path: `results/tables/${b.name}.tex`,
        bytes: 400,
        sha256: fakeSha(b.name),
        status: 'ok',
        provenance: { generator: 'code', script: 'orange:tables', runs: ids, tool: 'orange-table', keys: [], spec: { name: b.name, metrics: b.metrics, runs: b.runs ?? [] } },
        runs: ids.map(runRef),
        csv: true,
      };
      state.tables = [...state.tables.filter((x) => x.name !== b.name), tb].sort((a, x) => a.name.localeCompare(x.name));
      const out: TableInfo = { ...tb, warnings: [] };
      if (b.paper) {
        out.paper_path = `papers/${b.paper}/tables/${b.name}.tex`;
        out.input = `\\input{tables/${b.name}}`;
      }
      return json(out, 201);
    }

    // -- reproduction packages ------------------------------------------------------------------
    if (sub === '/repro' && method === 'POST') {
      const b = (body ?? {}) as ReproRequest;
      if (!b.paper && !b.runs?.length) return error(422, 'repro.nothing_to_export', 'nothing to export');
      if (b.paper && !deps.paperIds().includes(b.paper)) return error(404, 'papers.not_found', `There is no paper ${b.paper}.`, { paper: b.paper });
      const all = deps.runs();
      const chosen = b.paper ? all.filter((r) => r.mark === 'for_paper') : (b.runs ?? []).map((id) => all.find((r) => r.id === id)).filter((r): r is RunSummary => Boolean(r));
      const excluded = b.paper ? [] : (b.runs ?? []).flatMap((id) => {
        const r = all.find((x) => x.id === id);
        return !r ? [{ item: `runs/${id}`, reason: 'not_found' }] : r.mark === 'void' ? [{ item: `runs/${id}`, reason: 'void' }] : [];
      });
      const runs = chosen.filter((r) => r.mark !== 'void');
      const zip = b.zip !== false;
      const stem = `repro-${b.paper ?? 'runs'}-20261204-120000`;
      const name = zip ? `${stem}.zip` : stem;
      state.repro.push(name);
      const result: ReproResult = {
        name,
        path: `/home/user/project/results/repro/${name}`,
        relative_path: `results/repro/${name}`,
        zip,
        files: 23,
        bytes: 1_843_200,
        in_workspace: true,
        ...(zip ? { download: `/api/workspaces/${deps.wsId}/repro/${name}` } : {}),
        manifest: {
          scope: b.paper ? { paper: b.paper } : { runs: b.runs ?? [] },
          runs: runs.map((r) => r.id),
          values: runs.reduce((n, r) => n + r.ledger_count, 0),
          figures: b.paper ? 1 : 0,
          tables: b.paper ? 1 : 0,
          datasets: state.datasets.length,
          excluded: [...excluded, ...(b.include_code === false ? runs.map((r) => ({ item: `experiments/${r.experiment_id}/code`, reason: 'excluded' })) : [])],
        },
        warnings: [
          ...runs.filter((r) => state.runsDataDiffers.includes(r.id)).map((r) => ({ code: 'data_manifest_differs', run: r.id })),
          ...runs.filter((r) => r.provenance !== 'complete').map((r) => ({ code: 'provenance_partial', run: r.id, detail: r.missing_provenance.join(', ') })),
          ...runs.filter((r) => r.id === 'R0003').map((r) => ({ code: 'env_lock_missing', run: r.id })),
        ],
      };
      return json(result, 201);
    }
    if ((m = sub.match(/^\/repro\/([^/]+)$/)) && method === 'GET') {
      const name = decodeURIComponent(m[1]!);
      if (!state.repro.includes(name)) return error(404, 'repro.not_found', 'no package', { name });
      return new Response('PK', { status: 200, headers: { 'Content-Type': 'application/zip' } });
    }
    return null;
  };

  return { state, handle };
}
