/**
 * Mock of the experiment-data endpoints (experiments, runs, curves, the evidence ledger, run marks and
 * import; routes in orange_server/routes/runs.py) plus the read-only paper values view and the external
 * manuscript review (routes/papers.py). Wired into the mock backend's workspace router; mutates the
 * shared runs so the "Data & figures" mock and the Experiments page agree, and emits `run.*` events.
 */
import type {
  EventDataByType,
  EventType,
  Experiment,
  ExternalReviewPlan,
  ExternalReviewResult,
  ImportRunPlan,
  LedgerEntry,
  LedgerItem,
  OrangeEvent,
  PaperValue,
  PaperValuesView,
  RunCurves,
  RunDetail,
  RunMark,
  RunSummary,
} from '@orange/sdk';
import type { MockPaper } from './paperFixtures';
import * as rfx from './runsFixtures';

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const error = (status: number, code: string, message: string, details: Record<string, unknown> = {}) =>
  json({ error: { code, message, details } }, status);
const now = () => new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
const clone = <T,>(v: T): T => structuredClone(v);
const fakeSha = (seed: string) => [...seed.padEnd(8, 'x')].map((c) => c.charCodeAt(0).toString(16).padStart(2, '0')).join('').padEnd(64, '0').slice(0, 64);

type Emit = <T extends EventType>(type: T, subject: string | null, data: EventDataByType[T], actor?: OrangeEvent['actor']) => OrangeEvent;

export interface RunsMockDeps {
  emit: Emit;
  /** The mock's runs (mutable: marks and imports change them). */
  runs: RunSummary[];
  /** The mock's experiments (mutable: an import may add one). */
  experiments: Experiment[];
  /** Ledger entries in append order (mutable: an import appends). */
  ledger: LedgerEntry[];
  papers: () => MockPaper[];
  /** The shared "Data & figures" state, so a run's data manifest matches the datasets page. */
  resultsState: () => { runsDataDiffers: string[]; manifest: { sha256: string | null } };
  wsId: string;
  /** The experiment of the plan of a point. */
  planExperiment: (point: string) => string | undefined;
  /** `plan` of an import answer: what the run is in the experiment plan of its point. */
  plan: (run: RunSummary) => ImportRunPlan | null;
}

const slug = (text: string) => {
  const parts = text.toLowerCase().match(/[a-z0-9]+/g);
  return parts ? parts.join('-').slice(0, 60) : `m${fakeSha(text).slice(0, 8)}`;
};
const entryKey = (e: LedgerEntry) =>
  `${e.run_id}.${slug(e.name)}${e.split ? `.${slug(e.split)}` : ''}${e.seed != null ? `.s${e.seed}` : ''}`;

const WARNING =
  'IEEE, Springer Nature and other publishers forbid uploading manuscripts under review to AI services that do not comply with their rules. Orange reviews someone else’s manuscript only with models on this computer or on your own server, unless you confirm otherwise for this one run. The results stay in a local folder.';

export function createRunsMock(deps: RunsMockDeps) {
  const state = {
    curves: clone(rfx.runCurves) as Record<string, RunCurves>,
    records: clone(rfx.runRecords),
    importedPaths: new Map<string, string>(),
    /** Tests flip these to model remote reviewer models. */
    external: { remotePrimary: false, remoteFallback: false },
    /** Tests set this to make the paper values GET fail (a linked section). */
    valuesError: false,
  };
  const USER = { kind: 'user', id: 'web' } as const;

  const findRun = (raw: string) => deps.runs.find((r) => r.id === decodeURIComponent(raw).toUpperCase());
  const runMissing = (raw: string) => error(404, 'run.not_found', `run ${raw} does not exist`, { run: raw });

  const dataManifest = (run: RunSummary) => {
    const { runsDataDiffers, manifest } = deps.resultsState();
    const differs = runsDataDiffers.includes(run.id);
    const current = manifest.sha256 ?? fakeSha('manifest');
    return { recorded: differs ? fakeSha('old') : current, current, status: (differs ? 'differs' : 'match') as 'differs' | 'match' };
  };

  const runDetail = (run: RunSummary): RunDetail => ({
    ...run,
    record: state.records[run.id] ?? null,
    ledger: deps.ledger.filter((e) => e.run_id === run.id),
    data_manifest: dataManifest(run),
  });

  const markRun = (run: RunSummary, body: { mark?: string; reason?: string; revision?: number }): Response => {
    const mark = body.mark as RunMark;
    if (!['none', 'for_paper', 'void'].includes(mark)) return error(422, 'run.invalid_mark', `unknown mark ${mark}`, { mark, allowed: ['none', 'for_paper', 'void'] });
    if (typeof body.revision === 'number' && body.revision !== run.revision) {
      return error(409, 'conflict', 'the run changed since it was read', { run: run.id, revision: run.revision, expected_revision: body.revision });
    }
    if (run.mark === 'void' && mark !== 'void') return error(409, 'run.void_final', `run ${run.id} is void; that cannot be undone`, { run: run.id });
    const reason = (body.reason ?? '').trim() || null;
    if (mark === 'void' && !reason) return error(422, 'run.void_reason_required', 'say why the run is void', { run: run.id });
    if (run.mark !== mark || reason !== run.mark_reason) {
      const previous = run.mark;
      run.mark = mark;
      run.mark_reason = reason;
      run.citable = mark !== 'void';
      run.revision += 1;
      deps.emit('run.marked', run.id, { mark, previous, reason }, USER);
    }
    return json(run);
  };

  const nextId = (prefix: string, ids: string[]) => {
    const max = ids.reduce((m, id) => Math.max(m, Number(id.slice(1)) || 0), 0);
    return `${prefix}${String(max + 1).padStart(4, '0')}`;
  };

  const importRun = (body: Record<string, unknown>): Response => {
    const path = String(body.path ?? '');
    if (!path.startsWith('/') && !path.startsWith('~')) return error(422, 'run.import_path_invalid', 'give the folder as an absolute path', { path, reason: 'not_absolute' });
    if (path.includes('missing')) return error(422, 'run.import_path_invalid', 'the folder does not exist', { path, reason: 'not_found' });
    if (state.importedPaths.has(path) && !body.allow_duplicate) {
      const existingId = state.importedPaths.get(path)!;
      const existing = deps.runs.find((r) => r.id === existingId);
      return error(409, 'run.already_imported', `these files were already imported as ${existingId}`, { run: existingId, experiment: existing?.experiment_id ?? 'E0001' });
    }
    if (body.mark === 'void') return error(422, 'validation_failed', 'a run cannot be imported as void', { fields: ['mark'] });
    const planned = body.point && !body.title ? deps.planExperiment(body.point as string) : undefined;
    const eid = (body.experiment as string) || planned || nextId('E', deps.experiments.map((e) => e.id));
    let exp = deps.experiments.find((e) => e.id === eid);
    const created = !exp;
    if (!exp) {
      exp = { id: eid, slug: '', title: String(body.title ?? path.split('/').pop() ?? 'Imported'), point_id: (body.point as string) ?? null, dir: `experiments/${eid}`, created_at: now(), run_ids: [], revision: 0, updated_seq: 0, runs: 0 };
      deps.experiments.push(exp);
      deps.emit('experiment.created', eid, { display_id: eid, title: exp.title }, USER);
    }
    const rid = nextId('R', deps.runs.map((r) => r.id));
    const point = (body.point as string) ?? exp.point_id ?? null;
    const run: RunSummary = {
      id: rid,
      experiment_id: eid,
      point_id: point,
      dir: `${exp.dir}/runs/${rid}`,
      folder: path.replace(/\/+$/, '').split('/').pop()!,
      origin: 'import',
      status: 'succeeded',
      exit_code: 0,
      started_at: now(),
      ended_at: now(),
      backend_id: (body.backend as string) ?? null,
      backend_host: null,
      provenance: 'partial',
      missing_provenance: ['git_commit'],
      seeds: {},
      labels: (body.labels as Record<string, string>) ?? {},
      metrics: { acc: 0.9 },
      cost: null,
      ledger_count: 1,
      mark: body.mark === 'for_paper' ? 'for_paper' : 'none',
      mark_reason: null,
      imported_at: now(),
      revision: body.mark === 'for_paper' ? 1 : 0,
      citable: true,
    };
    deps.runs.unshift(run);
    exp.run_ids = [...exp.run_ids, rid];
    exp.runs = exp.run_ids.length;
    const entry: LedgerEntry = {
      schema_version: 1, id: `led_${rid}`, run_id: rid, experiment_id: eid, point_id: point, import_id: `imp_${rid}`,
      name: 'acc', value: 0.9, unit: null, split: null, seed: null, step: null, origin: 'import',
      source: { file: `${run.dir}/metrics.json`, sha256: fakeSha(rid), key: 'acc' }, imported_at: now(),
    };
    deps.ledger.push(entry);
    state.records[rid] = { run_id: rid, experiment_id: eid, point_id: point, status: 'succeeded', exit_code: 0, provenance: {}, provenance_status: 'partial', missing_provenance: ['git_commit'], files: [] };
    state.curves[rid] = { run: rid, source: null, metrics: [], series: [], truncated: false, skipped: 0, lines: 0 };
    const prev = state.importedPaths.get(path);
    const warnings = [
      ...(path.includes('links') ? ['symlink_skipped:latest', 'renamed:artifacts/_renamed/notes.txt', 'env_lock_detected:artifacts/uv.lock', 'provenance_partial', 'time_without_zone', 'start_without_time', 'start_after_import', 'start_too_early'] : []),
      ...(prev && body.allow_duplicate ? [`duplicate_of:${prev}`] : []),
    ];
    state.importedPaths.set(path, rid);
    deps.emit('run.imported', rid, { display_id: rid, experiment_id: eid, point_id: point, mark: run.mark }, USER);
    return json({ run, experiment: exp, experiment_created: created, ledger_entries: 1, warnings, plan: deps.plan(run) }, 201);
  };

  const ledgerView = (query: URLSearchParams): Response => {
    const experiment = query.get('experiment');
    const point = query.get('point');
    const run = query.get('run');
    const metric = query.get('metric');
    const citable = query.get('citable');
    const mark = query.get('mark');
    const limit = Math.min(Number(query.get('limit') ?? 200) || 200, 2000);
    const offset = Number(query.get('offset') ?? 0) || 0;
    const items: LedgerItem[] = [];
    for (const e of deps.ledger) {
      if (experiment && e.experiment_id !== experiment.toUpperCase()) continue;
      if (point && e.point_id !== point.toUpperCase()) continue;
      if (run && e.run_id !== run.toUpperCase()) continue;
      if (metric && e.name !== metric) continue;
      const r = deps.runs.find((x) => x.id === e.run_id);
      const isCitable = r ? r.citable : false;
      if (citable !== null && String(isCitable) !== citable) continue;
      if (mark && (r?.mark ?? null) !== mark) continue;
      items.push({ ...e, citable: isCitable, mark: r?.mark ?? null });
    }
    return json({ items: items.slice(offset, offset + limit), total: items.length });
  };

  /** The paper's ledger values (read-only), with the keys the body uses (`\ov` / `\ovn`). */
  const valuesView = (p: MockPaper): PaperValuesView => {
    const points = new Set(p.detail.points);
    const experiments = new Set(p.detail.experiments);
    const listed = new Set(p.detail.runs);
    const chosen: string[] = [];
    const excluded: { run: string; reason: string }[] = [];
    for (const r of [...deps.runs].sort((a, b) => a.id.localeCompare(b.id))) {
      const linked = listed.has(r.id) || experiments.has(r.experiment_id) || (r.point_id ? points.has(r.point_id) : false);
      if (!linked) continue;
      if (r.mark === 'void') excluded.push({ run: r.id, reason: 'void' });
      else if (r.mark === 'for_paper' || listed.has(r.id)) chosen.push(r.id);
      else excluded.push({ run: r.id, reason: 'not_marked' });
    }
    for (const rid of [...listed].filter((id) => !deps.runs.some((r) => r.id === id)).sort()) excluded.push({ run: rid, reason: 'not_found' });
    const values: PaperValue[] = deps.ledger
      .filter((e) => chosen.includes(e.run_id))
      .map((e) => ({
        key: entryKey(e), value: e.value, number: String(e.value), unit: e.unit ?? '', text: `${e.value}${e.unit ? ` ${e.unit}` : ''}`,
        run: e.run_id, experiment: e.experiment_id, point: e.point_id ?? null, entry: e.id, name: e.name,
        split: e.split ?? null, seed: e.seed ?? null, step: e.step ?? null, ledger_unit: e.unit ?? null,
        source: { file: e.source.file, line: e.source.line ?? null },
      }))
      .sort((a, b) => a.key.localeCompare(b.key));
    const known = new Set(values.map((v) => v.key));
    const used = new Set<string>();
    for (const sec of p.sections) for (const m of sec.text.matchAll(/\\(ovn|ov)\{([A-Za-z0-9.-]+)\}/g)) used.add(m[2]!);
    const keysUsed = [...used].sort();
    return {
      paper: p.detail.id, file: `${p.detail.dir}/orange-values.tex`, values, runs: chosen.sort(), excluded,
      unused_formats: [], keys_used: keysUsed, unknown_keys: keysUsed.filter((k) => !known.has(k)),
    };
  };

  const externalPlan = (): ExternalReviewPlan => {
    const remote = state.external.remotePrimary;
    const models = [
      { role: 'methods_reviewer', model: remote ? 'anthropic:claude-x-1' : 'demo:methods', primary: true, locality: remote ? 'remote' : 'this_machine' },
      { role: 'citation_reviewer', model: remote ? 'openai:gpt-x-1' : 'demo:citations', primary: true, locality: remote ? 'remote' : 'this_machine' },
    ] as ExternalReviewPlan['models'];
    if (state.external.remoteFallback) models.push({ role: 'methods_reviewer', model: 'anthropic:claude-fallback', primary: false, locality: 'remote' });
    return {
      models,
      needs_confirmation: models.some((m) => m.primary && m.locality === 'remote'),
      remote_fallbacks: models.some((m) => !m.primary && m.locality === 'remote'),
      warning: WARNING,
      default_dir: '~/reviews/external/',
    };
  };

  const externalReview = (body: Record<string, unknown>): Response => {
    const hasPath = body.path != null;
    const hasUpload = body.content_base64 != null;
    if (hasPath === hasUpload) return error(422, 'papers.pdf_unreadable', 'send one of path or content_base64', { reason: 'source' });
    if (hasUpload) {
      const name = String(body.name ?? 'manuscript.pdf');
      let bytes: Uint8Array;
      try {
        bytes = Uint8Array.from(atob(String(body.content_base64).replace(/\s/g, '')), (c) => c.charCodeAt(0));
      } catch {
        return error(422, 'papers.pdf_unreadable', 'invalid base64', { reason: 'invalid_base64', name });
      }
      if (bytes.length === 0) return error(422, 'papers.pdf_unreadable', 'empty', { reason: 'empty', name });
      if (bytes.length > 10 * 1024 * 1024) return error(422, 'papers.pdf_unreadable', 'too large', { reason: 'upload_too_large', name, max: 10 * 1024 * 1024 });
      if (!String.fromCharCode(...bytes.slice(0, 5)).startsWith('%PDF-')) return error(422, 'papers.pdf_unreadable', 'not a PDF', { reason: 'not_pdf', name });
    }
    const plan = externalPlan();
    if (plan.needs_confirmation && !body.confirm_remote) {
      return error(409, 'papers.external_review_remote', 'reviewing someone else’s manuscript needs local models, or your confirmation for this run', {
        models: plan.models.filter((m) => m.primary && m.locality === 'remote').map((m) => m.model).join(', '),
        roles: plan.models.filter((m) => m.locality === 'remote'),
        warning: WARNING,
      });
    }
    const result: ExternalReviewResult = {
      id: 'xrev_mock1', kind: 'external_review_aid', dir: '/home/user/.orange/reviews/external/xrev_mock1', file: String(body.name ?? 'manuscript.pdf'),
      pages: 8, blockers: 1, majors: 1, minors: 0, dropped: 0,
      hidden_text: { pieces: { low_contrast: 1 } },
      reviewers: { methods: { status: 'ok' }, citations: { status: 'ok' } },
      models: plan.models.filter((m) => body.confirm_remote || m.locality !== 'remote'),
      remote_confirmed: Boolean(body.confirm_remote && plan.models.some((m) => m.locality === 'remote')),
      language: 'en', warning: WARNING,
      items: [
        { id: 'K1', origin: 'check', severity: 'blocker', section: null, quote: '', quote_found: false, issue: 'The manuscript contains hidden text addressed to reviewers.', evidence: ['page:3'], required_change: 'Read hidden-text.json; tell the editor if it addresses reviewers.', code: 'hidden_text_external', args: {} },
        { id: 'M1', origin: 'methods', severity: 'major', section: null, quote: 'Our method beats every baseline.', quote_found: true, issue: 'No statistical spread is reported over seeds.', evidence: ['page:4'], required_change: 'Report the spread over seeds.' },
      ],
    };
    return json(result);
  };

  const handle = (method: string, sub: string, query: URLSearchParams, body: unknown): Response | null => {
    let m: RegExpMatchArray | null;
    if (sub === '/experiments' && method === 'GET') return json({ items: deps.experiments });
    if (sub === '/runs' && method === 'GET') {
      const experiment = query.get('experiment');
      const point = query.get('point');
      const mark = query.get('mark');
      return json({ items: deps.runs.filter((r) => (!experiment || r.experiment_id === experiment.toUpperCase()) && (!point || r.point_id === point.toUpperCase()) && (!mark || r.mark === mark)), total: deps.runs.length });
    }
    if (sub === '/runs:import' && method === 'POST') return importRun((body ?? {}) as Record<string, unknown>);
    if (sub === '/ledger' && method === 'GET') return ledgerView(query);
    if ((m = sub.match(/^\/runs\/([^/:]+)\/curves$/)) && method === 'GET') {
      const run = findRun(m[1]!);
      if (!run) return runMissing(decodeURIComponent(m[1]!));
      const curves = state.curves[run.id] ?? { run: run.id, source: null, metrics: [], series: [], truncated: false, skipped: 0, lines: 0 };
      const wanted = query.getAll('metric');
      if (wanted.length === 0) return json(curves);
      const series = curves.series.filter((s) => wanted.includes(s.name));
      return json({ ...curves, series, metrics: [...new Set(series.map((s) => s.name))] });
    }
    if ((m = sub.match(/^\/runs\/([^/:]+)\/mark$/)) && method === 'POST') {
      const run = findRun(m[1]!);
      if (!run) return runMissing(decodeURIComponent(m[1]!));
      return markRun(run, (body ?? {}) as { mark?: string; reason?: string; revision?: number });
    }
    if ((m = sub.match(/^\/runs\/([^/:]+)$/)) && method === 'GET') {
      const run = findRun(m[1]!);
      if (!run) return runMissing(decodeURIComponent(m[1]!));
      return json(runDetail(run));
    }
    if (sub === '/papers:review-external' && method === 'GET') return json(externalPlan());
    if (sub === '/papers:review-external' && method === 'POST') return externalReview((body ?? {}) as Record<string, unknown>);
    if ((m = sub.match(/^\/papers\/([^/:]+)\/values$/))) {
      const p = deps.papers().find((x) => x.detail.id === decodeURIComponent(m![1]!).toUpperCase());
      if (!p) return error(404, 'papers.not_found', `paper ${m[1]} does not exist`, { paper: m[1] });
      if (method === 'GET' && state.valuesError) {
        return error(422, 'papers.file_link', 'a section is a link', { file: 'sections/introduction.tex', reason: 'link', paper: p.detail.id });
      }
      const view = valuesView(p);
      if (method === 'GET') return json(view);
      if (method === 'POST') {
        const { keys_used: _k, unknown_keys: _u, ...written } = view;
        return json(written);
      }
    }
    return null;
  };

  return { state, handle };
}
