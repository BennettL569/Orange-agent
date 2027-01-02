/**
 * In-browser mock of the Orange REST + SSE + AG-UI API, used by `pnpm dev:mock`
 * (`VITE_ORANGE_MOCK=1`) and by the tests. It follows the contract the UI expects (see
 * web/sdk/src/types.ts), keeps state in memory, enforces `revision` (409) and `X-Orange-Client`,
 * and pushes domain events to mock EventSources.
 */
import {
  ACTIVE_JOB_STATES,
  RESUMABLE_JOB_STATES,
  RIGOR_ITEMS,
  SUPPORTED_API_VERSION,
  type AnswerRequest,
  type CacheLocationKind,
  type ChecklistEntry,
  type ConnectionTestResult,
  type DataFlowReport,
  type EditProviderRequest,
  type EventSourceFactory,
  type EventSourceLike,
  type EventDataByType,
  type EventType,
  type FetchLike,
  type HistoryStatus,
  type Job,
  type JobProgress,
  type ModelInfo,
  type ModelPrice,
  type OrangeEvent,
  type OrphanedJob,
  type PermissionAction,
  type PermissionMode,
  type PermissionRule,
  type PermissionsReport,
  type IgnoredProjectSetting,
  type PermissionsSettings,
  type PriceSource,
  type ProjectPermissionsSettings,
  type PointAction,
  type PointActionRequest,
  type PointStatus,
  type PointSummary,
  type AcceptPaperFormatRequest,
  type PaperFormatRequest,
  type AddPaperTemplateRequest,
  type PaperTemplate,
  type PaperTemplateReport,
  type PaperTemplateSample,
  type PaperWordRecord,
  type ProviderInfo,
  type ProviderKind,
  type RankList,
  type RateRequest,
  type ReferenceEntry,
  type ReferenceImportItem,
  type ReferenceImportPreview,
  type RetractionReport,
  type VerifyReferenceItem,
  type RoleRouting,
  type ImportCcfFileRequest,
  type ImportedOpinions,
  type ImportRankListRequest,
  type ResearchPoint,
  type ScoreDimension,
  type ScoreReviewRequest,
  type SkipRatingRequest,
  type EvidenceRequest,
  type ExperimentEvidence,
  type SnapshotEntry,
  type UpdateCheckError,
  type UpdateRelease,
  type UpdatesInfo,
  type VenueLevel,
} from '@orange/sdk';
import * as fx from './fixtures';
import { AUTHOR_NAMES, NO_BUILD_FACTS, PAPER_ACTIONS, createMockPapers, fakeSha, outlineView, roundSummaries, scaffoldOutline, type MockPaper } from './paperFixtures';
import { MOCK_FULLTEXTS, createMockReferences, entry as referenceEntry, referenceCounts } from './referenceFixtures';
import { createChatSkillsMock } from './chatSkillsMock';
import { createPlansMock, createPlansState } from './plansMock';
import { createRatingsMock, createRatingsState } from './ratingsMock';
import { createResultsMock } from './resultsMock';
import { createRunsMock } from './runsMock';
import * as rfx from './runsFixtures';
import { newOwnProfiles, venueProfilesRoute } from './venueProfilesMock';

export class MockEventSource implements EventSourceLike {
  readyState = 0;
  onopen: ((ev: Event) => unknown) | null = null;
  onerror: ((ev: Event) => unknown) | null = null;
  private listeners = new Map<string, ((ev: MessageEvent) => void)[]>();

  constructor(
    readonly url: string,
    private readonly registry: Set<MockEventSource>,
  ) {
    registry.add(this);
    setTimeout(() => {
      if (this.readyState === 2) return;
      this.readyState = 1;
      this.onopen?.(new Event('open'));
    }, 0);
  }

  addEventListener(type: string, listener: (ev: MessageEvent) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  dispatch(event: OrangeEvent): void {
    if (this.readyState === 2) return;
    const ev = new MessageEvent(event.type, { data: JSON.stringify(event), lastEventId: String(event.seq) });
    for (const l of this.listeners.get(event.type) ?? []) l(ev);
  }

  close(): void {
    this.readyState = 2;
    this.registry.delete(this);
  }
}

export interface MockBackendOptions {
  /** Advance running jobs and emit `job.progress` every few seconds (dev mode). */
  simulate?: boolean;
  /** Artificial latency per request (ms). */
  latencyMs?: number;
  /** Serve the workspace read-only, as one written by a newer Orange (`read_only_reason`). */
  readOnly?: 'schema' | 'events';
}

export interface RecordedRequest {
  method: string;
  path: string;
  query: URLSearchParams;
  headers: Headers;
  body: unknown;
}

const clone = <T,>(v: T): T => structuredClone(v);

/** Labels of the systems the mock's lists can have (the server localizes them). */
const LIST_LABELS: Record<string, string> = {
  ccf: 'CCF recommended list',
  jcr: 'JCR quartile',
  sjr: 'SJR quartile (SCImago)',
  cas2025: 'CAS journal ranking 2025 (final edition)',
  doaj: 'DOAJ',
};
/** Hosts each download may contact (`GET /venues/imports` → `downloads`; CCF_HOSTS / DOAJ_HOSTS in orange_core). */
const DOWNLOAD_HOSTS = {
  ccf: ['www.ccf.org.cn', 'api.openalex.org', 'ccfddl.com'],
  doaj: ['doaj.org', 'doaj-live-journal-csv.s3.amazonaws.com'],
};
/** The CCF page to open in a browser when the site refuses automatic downloads (`CCF_LANDING_URL`). */
const CCF_LANDING_URL = 'https://www.ccf.org.cn/Academic_Evaluation/By_category/';
/** `cas` → `cas2025`, like orange_core.venues.systems.canonical_system_id. */
const canonicalSystem = (id: string) => {
  const v = id.trim().toLowerCase().replace(/[\s-]+/g, '_');
  return ({ cas: 'cas2025', scimago: 'sjr' } as Record<string, string>)[v] ?? v;
};
/** UTF-8 text of a base64 upload. */
const decodeBase64 = (b64: string) => new TextDecoder().decode(Uint8Array.from(atob(b64), (c) => c.charCodeAt(0)));

/** Reference USD prices per 1M tokens for mock relay repricing (mirrors orange_core catalog). */
const MOCK_REF_PRICES: Record<string, { input: number; output: number; family: string; type?: string | null }> = {
  'claude-sonnet-4-5': { input: 3, output: 15, family: 'claude' },
  'claude-sonnet-4-5-20250929': { input: 3, output: 15, family: 'claude' },
  'claude-haiku-4-5-20251001': { input: 0.8, output: 4, family: 'claude' },
  'gpt-4o-mini': { input: 0.15, output: 0.6, family: 'gpt' },
  'deepseek-v3.2': { input: 0.27, output: 1.1, family: 'deepseek' },
  'deepseek-reasoner-v3.2': { input: 0.55, output: 2.19, family: 'deepseek' },
  'qwen3-max-2025-09-23': { input: 1.2, output: 6, family: 'qwen' },
  'bge-m3': { input: 0, output: 0, family: 'bge', type: 'embedding' },
};

function inferModelType(modelId: string): string | null {
  const leaf = modelId.split('/').pop()?.toLowerCase() ?? '';
  if (leaf.includes('rerank')) return 'reranking';
  if (leaf.includes('embedding') || leaf.includes('embed-') || leaf.startsWith('bge-')) return 'embedding';
  return null;
}

function mockHost(url: string | null | undefined): string | null {
  if (!url) return null;
  try {
    return new URL(url).hostname.toLowerCase();
  } catch {
    return null;
  }
}

const ENDPOINT_SUFFIX = /\/(?:chat\/completions|completions|responses|embeddings|messages|models)$/;

function normalizeMockUrl(raw: string, kind: ProviderKind): string | null {
  const trimmed = raw.trim();
  if (!trimmed || trimmed.includes('?') || trimmed.includes('#') || /\s/.test(trimmed)) return null;
  try {
    const parsed = new URL(trimmed);
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return null;
    if (!parsed.hostname || parsed.username || parsed.password) return null;
    let base = trimmed.replace(/\/+$/, '');
    const m = ENDPOINT_SUFFIX.exec(parsed.pathname.replace(/\/+$/, ''));
    if (m) base = base.slice(0, -m[0].length).replace(/\/+$/, '');
    if (kind === 'anthropic-compatible' && new URL(base).pathname.endsWith('/v1')) {
      base = base.slice(0, -3).replace(/\/+$/, '');
    }
    return base;
  } catch {
    return null;
  }
}

function createState() {
  return {
    workspaces: clone(fx.workspaces),
    points: clone(fx.points),
    questions: clone(fx.questions),
    jobs: clone(fx.jobs),
    reports: clone(fx.reports),
    direction: clone(fx.direction),
    budget: clone(fx.budget),
    config: clone(fx.config),
    venues: clone(fx.venues),
    ownProfiles: newOwnProfiles(),
    rankLists: clone(fx.rankLists),
    /** `true` models www.ccf.org.cn refusing the automatic download (403): open data only, with the warning. */
    ccfRefused: false,
    /** `true` once a CCF PDF was uploaded (`POST /venues/imports/ccf`): a later refused download keeps it. */
    ccfFileUploaded: false,
    providers: clone(fx.providers),
    models: clone(fx.models),
    /** Cached discovered model lists per provider (`GET /providers/{id}/models`). */
    providerModels: {} as Record<string, { base_url: string | null; fetched_at: string; ids: string[] }>,
    /** Optional per-provider discovered model ids returned on refresh / test (tests). */
    providerModelCatalog: {} as Record<string, string[]>,
    /** Optional per-provider connection test override (tests: e.g. `base_url_needs_version`). */
    providerTestResults: {} as Record<string, ConnectionTestResult>,
    /** Optional per-`provider:model` paid probe override (tests). */
    providerModelTestResults: {} as Record<string, ConnectionTestResult>,
    routing: clone(fx.routing),
    apis: clone(fx.apis),
    appConfig: clone(fx.appConfig),
    updates: {
      /** The mock release list (newest first); empty: no release published yet → 502 `updates.feed_not_found`. */
      feed: clone(fx.updateFeed),
      /** The last successful check (`null`: never checked). */
      checked: null as { channel: 'stable' | 'beta'; at: string; latest: UpdateRelease | null } | null,
      error: null as UpdateCheckError | null,
      /** `false` models demo mode (409 `updates.offline`). */
      canCheck: true,
    },
    compute: clone(fx.computeBackends),
    crashReports: clone(fx.crashReports),
    runs: clone(fx.runs),
    experiments: clone(rfx.experiments),
    ledger: clone(rfx.ledgerEntries),
    budgetReport: clone(fx.budgetReport),
    packs: [] as string[],
    /** sha256 of the PDFs uploaded with `POST …/points:pdf` (a point may then name them as `stored`). */
    uploadedPdfs: new Set<string>(),
    /** Chat attachments per conversation (thread id). */
    attachments: new Map<string, { name: string; size: number; media_type: 'md' | 'txt' | 'pdf' }[]>(),
    archivedFrom: new Map<string, PointStatus>(),
    /** An imported project: how many ratings and archive reasons came with it, and whose they are. */
    imported: null as ImportedOpinions | null,
    ratings: createRatingsState(),
    plans: createPlansState(),
    papers: createMockPapers(),
    templates: [
      { id: 'article-en', name: 'General article', layer: 'builtin', languages: ['en'], venues: [], imported: false, state: 'ready', short_title: false },
      { id: 'article-zh-cn', name: 'General article (Chinese)', layer: 'builtin', languages: ['zh-CN'], venues: [], imported: false, state: 'ready', short_title: false },
      { id: 'neurips-2027', name: 'NeurIPS 2027', layer: 'user', languages: ['en'], venues: ['neurips'], imported: true, state: 'ready', short_title: true },
      { id: 'my-conf', name: 'My conference', layer: 'user', languages: ['en'], venues: [], imported: false, state: 'ready', short_title: false },
    ] as PaperTemplate[],
    /** What the next import or trial finds; tests change it. */
    templateReport: {
      imported_at: '2026-11-28T12:00:00Z',
      sample: 'sample.tex',
      licence: null,
      supported: true,
      main: '/home/ada/.orange/templates/neurips-2027/main.tex',
      pdf: true,
      notes: [{ code: 'no_place_for_keywords', items: [] }],
      unused: [{ why: 'installer', count: 2, files: ['style.ins', 'style.dtx'] }],
      trial: { ok: true, pages: 3, columns: 2, found: ['title', 'abstract'], missing: ['keywords'] },
    } as PaperTemplateReport,
    /** Several sample papers among the files of an import: it asks which one. */
    templateSamples: [] as PaperTemplateSample[],
    references: createMockReferences(),
    history: {
      status: 'ok' as HistoryStatus,
      hide_git: true,
      auto_commit: true,
      items: clone(fx.historyEntries),
      last_rollback: null as Record<string, unknown> | null,
      /** Active jobs blocking maintenance (cache move / rollback); empty by default for dev:mock, settable in tests. */
      activeJobs: [] as string[],
      /** Extra preview blockers (e.g. `snapshots.schema_mismatch`) for tests. */
      extraBlockers: [] as string[],
      changedFiles: clone(fx.rollbackChangedFiles),
      /** Optional override for `changed_total` (defaults to `changedFiles.length`). */
      changedTotal: null as number | null,
    },
  };
}
export type MockState = ReturnType<typeof createState>;

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const error = (status: number, code: string, message: string, details: Record<string, unknown> = {}) =>
  json({ error: { code, message, details } }, status);
const now = () => new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');

/**
 * What the server's point model refuses in a card patch (`PointService.edit` / confirm): every text
 * field — also inside `validation` and `resources` — must be a string, `risks` / `datasets` lists of
 * strings. Returns the errors as the server lists them (`details.errors`), empty when the patch is fine.
 */
export function cardPatchErrors(patch: Record<string, unknown>): { loc: string; msg: string }[] {
  const errors: { loc: string; msg: string }[] = [];
  const isStr = (v: unknown) => typeof v === 'string';
  const strings = (v: unknown) => Array.isArray(v) && v.every(isStr);
  const need = (ok: boolean, loc: string, msg = 'Input should be a valid string') => {
    if (!ok) errors.push({ loc, msg });
  };
  for (const k of ['title', 'problem', 'hypothesis', 'motivation', 'method', 'claimed_delta']) if (k in patch) need(isStr(patch[k]), k);
  if ('risks' in patch) need(strings(patch.risks), 'risks', 'Input should be a valid list');
  const nested = (name: string, value: unknown, fields: string[]) => {
    if (!value || typeof value !== 'object' || Array.isArray(value)) return need(false, name, 'Input should be a valid dictionary');
    const v = value as Record<string, unknown>;
    for (const k of fields) if (k in v) need(isStr(v[k]), `${name}.${k}`);
    return undefined;
  };
  if ('validation' in patch) {
    nested('validation', patch.validation, ['mve_plan', 'success_threshold', 'kill_criteria', 'upgrade_experiment']);
    const kind = (patch.validation as Record<string, unknown> | null)?.kind;
    if (kind !== undefined) need(kind === 'experiment' || kind === 'reasoning' || kind === 'undecided', 'validation.kind', 'Input should be a valid enum member');
  }
  if ('resources' in patch) {
    nested('resources', patch.resources, ['compute']);
    const r = patch.resources as Record<string, unknown> | null;
    if (r && 'datasets' in r) need(strings(r.datasets), 'resources.datasets', 'Input should be a valid list');
    if (r && 'est_cost_cny' in r) need(r.est_cost_cny === null || typeof r.est_cost_cny === 'number', 'resources.est_cost_cny', 'Input should be a valid number');
  }
  return errors;
}

const DECISION_RANK: Record<PermissionAction, number> = { allow: 0, ask: 1, deny: 2 };
const KNOWN_TOOL_TARGETS = new Set(['*', ...fx.permissionTools.map((t) => t.name), ...fx.permissionTools.map((t) => `group:${t.group}`)]);

/** Agent roles (orange_core.models.roles ROLES); the judge and the review panel are panels. */
const KNOWN_ROLES = new Set([
  'orchestrator', 'direction_clarifier', 'approval_reviewer', 'explorer', 'literature_scout', 'novelty_critic',
  'judge', 'venue_assessor', 'experiment_designer', 'experiment_engineer', 'run_monitor', 'data_analyst',
  'writer', 'typesetter', 'citation_verifier', 'reviewer', 'outliner', 'section_writer', 'latex_fixer',
  'methods_reviewer', 'citation_reviewer', 'review_panel', 'area_chair', 'embedder', 'reranker',
]);
const PANEL_ROLES = new Set(['judge', 'review_panel']);
const PANEL_MIN_SIZE: Record<string, number> = { judge: 3, review_panel: 2 };
const PANEL_MIN_FAMILIES = 2;

/** GET /permissions, simplified from orange_capabilities.permissions (deny > ask > allow; unknown targets deny side effects). */
function permissionsReport(state: MockState, ws: string | null): PermissionsReport {
  const app: PermissionsSettings = { project_may_relax: false, mode: 'default', rules: [], approvals_reviewer: 'user', ...(state.appConfig.permissions ?? {}) };
  const project: ProjectPermissionsSettings | null = ws
    ? { mode: null, rules: [], approvals_reviewer: null, ...((state.config.permissions as ProjectPermissionsSettings | undefined) ?? {}) }
    : null;
  const order: PermissionMode[] = ['read_only', 'default', 'accept_edits', 'bypass'];
  const ignored: IgnoredProjectSetting[] = [];
  let mode = app.mode;
  let reviewer = app.approvals_reviewer;
  if (project?.mode) {
    if (app.project_may_relax || order.indexOf(project.mode) <= order.indexOf(app.mode)) mode = project.mode;
    else ignored.push({ kind: 'mode', value: project.mode });
  }
  if (project?.approvals_reviewer) {
    if (app.project_may_relax || project.approvals_reviewer === 'user' || reviewer === 'auto_review') reviewer = project.approvals_reviewer;
    else ignored.push({ kind: 'approvals_reviewer', value: project.approvals_reviewer });
  }
  const stored = [...app.rules.map((r) => ({ ...r, level: 'app' as const })), ...(project?.rules ?? []).map((r) => ({ ...r, level: 'project' as const }))];
  const problems = stored.map((r) => r.tool).filter((tool) => !KNOWN_TOOL_TARGETS.has(tool));
  const rules = stored.filter((rule) => {
    if (rule.level === 'app' || app.project_may_relax || rule.action !== 'allow') return true;
    ignored.push({ kind: 'rule', rule });
    return false;
  });
  const decide = (row: (typeof fx.permissionTools)[number], m: PermissionMode): PermissionAction => {
    if (row.side_effects && problems.length) return 'deny';
    if (row.side_effects && m === 'read_only') return 'deny';
    const targets = rules.filter((r) => r.tool === '*' || r.tool === row.name || r.tool === `group:${row.group}`);
    const matching = targets.filter((r) => r.resource === '*' || r.resource === row.resource);
    if (row.resource?.startsWith('arg:')) {
      if (matching.some((r) => r.action === 'deny' && r.resource === '*')) return 'deny';
      if (row.decisions[m] === 'ask' || targets.some((r) => r.action === 'ask')) return 'ask';
      return 'allow';
    }
    if (!matching.length) return row.decisions[m];
    // rules apply before the mode's default: the strictest matching rule wins
    return matching.map((r) => r.action).reduce((a, b) => (DECISION_RANK[b] > DECISION_RANK[a] ? b : a));
  };
  return {
    workspace: ws,
    app,
    project,
    effective: { mode, approvals_reviewer: reviewer, rules },
    project_may_relax: app.project_may_relax,
    ignored_project_settings: ignored,
    problems,
    reviewer_routed: false,
    tools: fx.permissionTools.map((row) => ({
      ...row,
      decision: decide(row, mode),
      decisions: { default: decide(row, 'default'), accept_edits: decide(row, 'accept_edits'), read_only: decide(row, 'read_only'), bypass: decide(row, 'bypass') },
    })),
  };
}

/** GET /privacy/dataflow: the fixture with the project's privacy modes applied to the models. */
function dataflowReport(state: MockState, ws: string | null): DataFlowReport {
  const privacy = ws ? state.config.privacy : undefined;
  const localOnly = privacy?.local_models_only === true;
  const zdrOnly = privacy?.zdr_only === true;
  const report = clone(fx.dataflow);
  report.workspace = ws;
  report.scope = ws ? 'project' : 'app';
  report.local_models_only = localOnly;
  report.zdr_only = zdrOnly;
  report.crash_reports = state.appConfig.telemetry?.crash_reports === true;
  for (const entry of report.entries) {
    if (entry.feature === 'telemetry.crash_reports') {
      entry.status = report.crash_reports ? 'local' : 'off';
      entry.reason = report.crash_reports ? 'kept_locally' : 'crash_reports_off';
    }
    for (const m of entry.models) m.refused_by = localOnly && m.locality === 'remote' ? 'local_only' : zdrOnly && !m.zdr ? 'zdr_only' : null;
    const refused = entry.models.find((m) => m.refused_by);
    if (entry.models.length && entry.models.every((m) => m.refused_by)) {
      entry.status = 'refused';
      entry.reason = refused!.refused_by;
    }
  }
  return report;
}

function deepMerge(target: Record<string, unknown>, patch: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = { ...target };
  for (const [k, v] of Object.entries(patch)) {
    const cur = out[k];
    out[k] =
      v && typeof v === 'object' && !Array.isArray(v) && cur && typeof cur === 'object' && !Array.isArray(cur)
        ? deepMerge(cur as Record<string, unknown>, v as Record<string, unknown>)
        : v;
  }
  return out;
}

export function createMockBackend(options: MockBackendOptions = {}) {
  const state = createState();
  if (options.readOnly) {
    state.workspaces[0]!.read_only = true;
    state.workspaces[0]!.read_only_reason = options.readOnly;
  }
  const sources = new Set<MockEventSource>();
  const requests: RecordedRequest[] = [];
  const failures: { method: string; path: RegExp; response: () => Response }[] = [];
  let seq = 100;
  /** Whether this browser holds a session cookie (`expired` codes model a fresh browser, `used` an already-signed-in one). */
  let session = true;
  /** `GET /jobs/orphaned` entries (add some with {@link addOrphan}). */
  const orphans: OrphanedJob[] = [];

  /** `[updates]` of the app config with the server's defaults. */
  const updateSettings = () => ({ channel: 'stable' as const, auto_check: false, remind: true, ...(state.appConfig.updates ?? {}) });
  /** `GET /updates` like orange_server.routes.updates.updates_json (versions compared as plain strings). */
  const updatesInfo = (): UpdatesInfo => {
    const settings = updateSettings();
    const checked = state.updates.checked?.channel === settings.channel ? state.updates.checked : null;
    const latest = checked?.latest ?? null;
    const errorNewer = state.updates.error && (!checked || (state.updates.error.at ?? '') > checked.at);
    return {
      current_version: fx.installedVersion,
      channel: settings.channel,
      auto_check: settings.auto_check,
      remind: settings.remind,
      feed_host: 'api.github.com',
      checked_at: checked?.at ?? null,
      latest,
      update_available: latest !== null && latest.version !== fx.installedVersion,
      error: errorNewer ? state.updates.error : null,
      can_check: state.updates.canCheck,
      update_command: 'orange self update',
    };
  };

  const emit = <T extends EventType>(type: T, subject: string | null, data: EventDataByType[T], actor: OrangeEvent['actor'] = { kind: 'system', id: 'mock' }): OrangeEvent => {
    seq += 1;
    const event: OrangeEvent = { v: 1, seq, id: `evt_mock_${seq}`, ts: now(), type, actor, subject, data };
    for (const s of sources) if (s.url.includes(`/workspaces/${encodeURIComponent(fx.WS_ID)}/events`)) s.dispatch(event);
    return event;
  };

  const ratings = createRatingsMock({
    points: () => state.points,
    state: state.ratings,
    enabled: () => state.config.explore?.use_my_reasons ?? true,
    primaryTarget: (p) => primaryTarget(p),
    imported: () => state.imported,
    user: { kind: 'user', id: 'web' },
    save: (p, type, data) => {
      touch(p);
      return emit(type, p.id, data as EventDataByType[typeof type], WEB_USER);
    },
  });

  /** Datasets, data manifest, figures, charts, tables and reproduction packages ("Data & figures"). */
  const results = createResultsMock({
    emit,
    runs: () => state.runs,
    paperIds: () => state.papers.map((p) => p.detail.id),
    wsId: fx.WS_ID,
  });

  /** Chat conversations (the scripted chat's history) and skills (overrides, diffs, script consent). */
  const chatSkills = createChatSkillsMock({
    wsId: fx.WS_ID,
    jobs: () => state.jobs,
    dropAttachments: (threadId) => state.attachments.delete(threadId),
  });

  /** Experiment plans of the points, and the results beside them. */
  const plans = createPlansMock({
    points: () => state.points,
    runs: () => state.runs,
    experiments: () => state.experiments,
    ledger: () => state.ledger,
    state: state.plans,
    user: { kind: 'user', id: 'web' },
    emit,
    newExperiment: (title, point) => {
      const id = nextId('E', state.experiments);
      state.experiments.push({ id, slug: '', title, point_id: point, dir: `experiments/${id}`, created_at: now(), run_ids: [], revision: 0, updated_seq: 0, runs: 0 });
      emit('experiment.created', id, { display_id: id, title }, WEB_USER);
      return id;
    },
  });

  /** Experiments, runs, curves, the ledger, marks/import, the paper values view and external review. */
  const runs = createRunsMock({
    emit,
    runs: state.runs,
    experiments: state.experiments,
    ledger: state.ledger,
    papers: () => state.papers,
    resultsState: () => results.state,
    wsId: fx.WS_ID,
    planExperiment: plans.experiment,
    plan: plans.afterImport,
  });

  const nextId = (prefix: string, existing: { id: string }[]) => {
    const max = existing.reduce((m, e) => Math.max(m, Number(e.id.slice(1)) || 0), 0);
    return `${prefix}${String(max + 1).padStart(4, '0')}`;
  };

  const summary = () => {
    const primary = state.workspaces.find((w) => w.id === fx.WS_ID)!;
    const counts: Partial<Record<PointStatus, number>> = {};
    for (const p of state.points) counts[p.status] = (counts[p.status] ?? 0) + 1;
    const open = state.questions.filter((q) => q.status === 'open');
    return {
      ...primary,
      agent_language: state.config.locale.agent_language,
      ui_locale: state.config.locale.ui_locale,
      counts_by_status: counts,
      open_questions: open.length,
      blocking_questions: open.filter((q) => q.blocking).length,
      running_jobs: state.jobs.filter((j) => ACTIVE_JOB_STATES.includes(j.state)),
      budget: state.budget,
      last_seq: seq,
    };
  };

  const WEB_USER = { kind: 'user', id: 'web' } as const;

  /** +1 revision; transitions also get a core-style history entry (pins / flags do not). */
  const touch = (p: ResearchPoint, transition?: { action: string; from: PointStatus; to: PointStatus; reason?: string | null }) => {
    p.revision += 1;
    p.updated_at = now();
    if (transition) p.history = [...p.history, { actor: WEB_USER, reason: null, ts: p.updated_at, ...transition }];
  };

  const LEVEL_RANK: Record<VenueLevel, number> = { meets: 3, borderline: 2, below: 1, out_of_scope: 0 };
  const PRIORITY_RANK: Record<string, number> = { primary: 0, secondary: 1, fallback: 2 };
  const targets = () => state.config.venues?.targets ?? [];
  const primaryTarget = (p: ResearchPoint) =>
    p.primary_venue ?? targets().find((x) => x.priority === 'primary')?.id ?? targets()[0]?.id ?? null;

  /** Matches core `revision_pending(point)` (orange_core/points/model.py); also honours an explicit fixture flag. */
  const isRevisionPending = (p: ResearchPoint): boolean => {
    if (typeof p.revision_pending === 'boolean') return p.revision_pending;
    const latest = p.revisions?.at(-1)?.seq;
    if (typeof latest !== 'number') return false;
    const lastFinish = Math.max(0, ...(p.history ?? []).filter((h) => h.action === 'finish_verify').map((h) => h.seq ?? 0));
    return latest > lastFinish;
  };

  /** Core `check_outdated(point)` compares digests; here a revision or an edit of the text stands for another digest. */
  const isCheckOutdated = (p: ResearchPoint): boolean =>
    isRevisionPending(p) || (p.flags.stale_reasons ?? []).includes('edited_after_verification');

  const openFixes = (p: ResearchPoint): number | null =>
    p.reasoning_check ? p.reasoning_check.defects.filter((d) => d.state === 'todo' && !d.done).length : null;
  const hasEarlierReviewRule = (p: ResearchPoint): boolean =>
    (p.reasoning_reviews?.length ?? 0) > 0 &&
    !p.reasoning_check &&
    p.evidence_type !== 'experiment' &&
    ['verified', 'below_bar', 'rejected', 'inconclusive', 'selected', 'in_progress', 'completed'].includes(p.status);

  /** Core `PointService.summary()` (orange_core/points/service.py), as the real list endpoint returns it. */
  const summaryRow = (p: ResearchPoint): PointSummary => {
    const threshold = LEVEL_RANK[state.config.venues?.save_threshold ?? 'borderline'];
    const order = [...targets()].sort((a, b) => (PRIORITY_RANK[a.priority] ?? 3) - (PRIORITY_RANK[b.priority] ?? 3)).map((x) => x.id);
    const rank = (id: string) => (order.includes(id) ? order.indexOf(id) : order.length);
    const outdated = new Set(p.outdated_verdicts ?? []);
    const best = p.venue_fit
      .filter((v) => !outdated.has(v.target_id) && LEVEL_RANK[v.level] >= threshold)
      .sort((a, b) => LEVEL_RANK[b.level] - LEVEL_RANK[a.level] || rank(a.target_id) - rank(b.target_id))[0];
    const scored = (d: 'N' | 'F') => p.scores[d]?.value ?? null;
    return {
      id: p.id,
      slug: p.slug,
      title: p.title,
      origin: p.origin,
      status: p.status,
      stage: p.stage,
      evidence_type: p.evidence_type,
      open_fixes: openFixes(p),
      earlier_review_rule: hasEarlierReviewRule(p),
      conclusion: p.conclusion?.value ?? null,
      primary_target: primaryTarget(p),
      primary_score: p.composite ?? null,
      passes_gates: (scored('N') ?? -1) >= 2 && (scored('F') ?? -1) >= 2 && !['rejected', 'below_bar'].includes(p.status),
      legacy_scores: Boolean(p.legacy_scores),
      best_target: best?.target_id ?? null,
      best_level: best?.level ?? null,
      cost_usd: p.cost_usd,
      pinned: p.pinned,
      needs_input: p.flags.needs_input,
      paused: p.flags.paused,
      failed: p.flags.failed,
      stale: p.flags.stale,
      revision_pending: isRevisionPending(p),
      check_outdated: isCheckOutdated(p),
      negative_memory: Boolean(p.negative_memory),
      needs_human_review: Object.values(p.scores).some((d) => d?.needs_human_review),
      revision: p.revision,
      created_at: p.created_at,
      updated_at: p.updated_at,
    };
  };
  const REVISABLE_STATUSES: readonly PointStatus[] = ['rejected', 'inconclusive', 'below_bar'];
  const verifyJobTargets = (j: Job): string[] => {
    const raw = j.params?.point_ids ?? j.params?.ids;
    if (Array.isArray(raw)) return raw.filter((x): x is string => typeof x === 'string');
    if (typeof raw === 'string') return raw.split(',').map((x) => x.trim()).filter(Boolean);
    return [];
  };
  const reviseRefusalReason = (p: fx.MockPoint, allowQueued = false): string | null => {
    if (p.origin !== 'agent') return 'user_origin';
    const open = openFixes(p) ?? 0;
    const revisable = REVISABLE_STATUSES.includes(p.status) || (p.status === 'verified' && open > 0);
    const allowed = revisable || (allowQueued && p.status === 'queued');
    if (!allowed) return 'wrong_status';
    const n = p.scores.N?.value ?? null;
    const f = p.scores.F?.value ?? null;
    const e = p.scores.E?.value ?? null;
    if (p.refuted_by || p.ethics_block || (n !== null && n < 2) || (f !== null && f < 2)) return 'hard_gate';
    const ev = p.experiment_evidence;
    if ((ev && ev.valid !== false && !ev.card_changed && (ev.void_runs?.length ?? 0) === 0) || (p.evidence_type === 'experiment' && e === 0)) {
      return 'experiment_evidence';
    }
    if (open === 0 && !(p.reasoning_reviews ?? []).some((r) => !r.passed)) return 'no_failed_review';
    return null;
  };
  const hasActiveVerifyJob = (pid: string): boolean =>
    state.jobs.some((j) => j.kind === 'verify' && ACTIVE_JOB_STATES.includes(j.state) && verifyJobTargets(j).includes(pid));
  const canRevise = (p: fx.MockPoint): boolean =>
    reviseRefusalReason(p, false) === null && !isRevisionPending(p) && !p.flags.needs_input && !p.flags.paused && !hasActiveVerifyJob(p.id);
  const detail = (p: fx.MockPoint) => ({
    ...p,
    primary_target: primaryTarget(p),
    open_fixes: openFixes(p),
    earlier_review_rule: hasEarlierReviewRule(p),
    can_revise: canRevise(p),
    revision_pending: isRevisionPending(p),
    check_outdated: isCheckOutdated(p),
    ratings: p.ratings ?? [],
    note_withheld: ratings.withheld(p),
    note_source: ratings.source(p),
    card_digest: ratings.digest(p),
  });

  /** UI action → core state-machine action, per status (plan §5.2). */
  const VERIFY_ACTION: Partial<Record<PointStatus, string>> = { candidate: 'enqueue', unverified: 'request_verify', inconclusive: 'retry' };

  const pointAction = (p: fx.MockPoint, action: PointAction, body: PointActionRequest): Response | null => {
    const from = p.status;
    state.ratings.touched.add(p.id);
    const invalid = (reason: string) =>
      error(409, 'point.invalid_transition', `action '${action}' is not allowed for a point in status '${from}' (${reason})`, {
        status: from,
        action,
        reason,
      });
    const to = (status: PointStatus, coreAction: string) => {
      p.status = status;
      touch(p, { action: coreAction, from, to: status });
      emit('point.transitioned', p.id, { from, to: status, action: coreAction }, WEB_USER);
    };
    switch (action) {
      case 'verify': {
        if (body.revise) {
          const reason = reviseRefusalReason(p, false);
          if (reason) return error(409, 'point.revise_refused', `research point ${p.id} cannot be revised (${reason})`, { point_id: p.id, reason });
        }
        if (from === 'queued' || from === 'verifying') return null; // returned unchanged
        const recheck =
          (from === 'verified' || from === 'below_bar' || from === 'rejected') &&
          (p.flags.stale || isRevisionPending(p) || isCheckOutdated(p) || hasEarlierReviewRule(p) || Boolean(body.revise));
        const core = recheck ? 'recheck' : VERIFY_ACTION[from];
        if (!core) return ['verified', 'below_bar', 'rejected'].includes(from) ? invalid('not_stale') : invalid('not_allowed');
        if (p.flags.needs_input) return invalid('needs_input');
        if (p.flags.paused) return invalid('paused');
        to('queued', core);
        return null;
      }
      case 'select':
        if (from !== 'verified') break;
        if (isRevisionPending(p) && p.evidence_type !== 'experiment') return invalid('revision_pending');
        if (!body.direction_confirmed) return invalid('direction_not_confirmed');
        if (!body.primary_venue) return invalid('primary_venue_missing');
        p.primary_venue = body.primary_venue;
        to('selected', 'select');
        return null;
      case 'start_work':
        if (from !== 'selected') break;
        p.stage = 'planning';
        to('in_progress', 'start_work');
        return null;
      case 'advance_stage': {
        if (from !== 'in_progress') return invalid('stage_not_in_progress');
        const order = ['planning', 'experimenting', 'analyzing', 'writing', 'reviewing'];
        if (!body.stage) return invalid('stage_missing');
        if (body.stage === p.stage) return invalid('stage_unchanged');
        if (p.stage && order.indexOf(body.stage) < order.indexOf(p.stage) && !body.reason?.trim()) return invalid('stage_backward_needs_reason');
        p.stage = body.stage;
        touch(p, { action: 'advance_stage', from, to: from });
        emit('point.transitioned', p.id, { from, to: from, action: 'advance_stage', stage: body.stage }, WEB_USER);
        return null;
      }
      case 'complete':
        if (from !== 'in_progress') break;
        to('completed', 'complete');
        return null;
      case 'purge':
        if (from !== 'archived') break;
        if (!body.confirm) return error(422, 'point.purge_not_confirmed', 'Deleting a research point cannot be undone: confirm it.');
        state.points = state.points.filter((x) => x.id !== p.id);
        delete state.plans.plans[p.id];
        emit('point.purged', p.id, { from }, WEB_USER);
        return new Response(null, { status: 204 });
      case 'archive': {
        // on an archived point: a new reason and / or "never suggest again" (core `PointService.archive`)
        const amend = from === 'archived';
        if (amend && !body.reason && !body.negative_memory && !(body.reason === '' && p.archive_reason_typed)) return invalid('already_archived');
        if (!amend) state.archivedFrom.set(p.id, from);
        p.archived_from = state.archivedFrom.get(p.id) ?? null;
        p.archive_reason = (body.reason ?? (amend ? p.archive_reason : null)) || null;
        p.archive_reason_typed = Boolean(p.archive_reason) && (body.reason !== undefined || Boolean(p.archive_reason_typed));
        p.archived_by_user = true;
        p.negative_memory = Boolean(body.negative_memory) || (amend && Boolean(p.negative_memory)) || p.archived_from === 'rejected' || p.archived_from === 'below_bar';
        p.status = 'archived';
        touch(p, { action: 'archive', from, to: 'archived', reason: p.archive_reason });
        state.ratings.archived.set(
          p.id,
          emit('point.archived', p.id, { action: 'archive', from, negative_memory: p.negative_memory, reason: p.archive_reason }, WEB_USER).seq,
        );
        return null;
      }
      case 'restore':
        if (from !== 'archived') break;
        p.archived_from = null;
        p.archive_reason = null;
        p.archive_reason_typed = false;
        p.archived_by_user = false;
        p.negative_memory = false;
        to(state.archivedFrom.get(p.id) ?? (p.origin === 'user' ? 'unverified' : 'candidate'), 'restore');
        return null;
      case 'pin':
      case 'unpin':
        p.pinned = action === 'pin';
        touch(p);
        emit(`point.${action}ned`, p.id, {}, WEB_USER);
        return null;
      case 'pause':
      case 'resume':
        p.flags = { ...p.flags, paused: action === 'pause' };
        touch(p);
        emit('point.flagged', p.id, { flag: 'paused', value: p.flags.paused }, WEB_USER);
        return null;
    }
    return invalid('not_allowed');
  };

  /** Analyze jobs started by PUT /direction that have not reported yet. */
  const pendingAnalyses: string[] = [];
  const CHECKS: [ChecklistEntry['item'], RegExp][] = [
    ['domain', /\S{4,}/],
    ['problem', /\b(problem|question|predict|estimat|detect|classif)/i],
    ['method', /\b(operator|network|model|method|learning|transformer)/i],
    ['data', /\b(data|dataset|benchmark|corpus)/i],
    ['metric', /\b(error|accuracy|metric|f1|l2|auc|rmse)/i],
    ['compute', /\b(gpu|cpu|compute|tpu)/i],
  ];
  /** Finish pending direction analyses: checklist from keywords, `direction.analyzed`, job completed. */
  const finishAnalyses = () => {
    for (const id of pendingAnalyses.splice(0)) {
      const job = state.jobs.find((j) => j.id === id);
      if (!job || job.state !== 'running') continue;
      const checklist = CHECKS.map(([item, re]) => ({ item, present: re.test(state.direction.text), value: null }));
      const missing = checklist.filter((c) => !c.present).length;
      state.direction = { ...state.direction, checklist, kind: missing >= 3 ? 'rough' : 'detailed' };
      job.state = 'completed';
      job.progress = job.progress ? { ...job.progress, phase: 'done', agents: [] } : null;
      emit('direction.analyzed', 'direction', { kind: missing >= 3 ? 'coarse' : 'detailed', missing: checklist.filter((c) => !c.present).map((c) => c.item), job_id: id });
      emit('job.state_changed', id, { from: 'running', to: 'completed' });
    }
  };

  const newJob = (kind: Job['kind'], params: Record<string, unknown>): Job => {
    const maxRounds = kind === 'explore' ? Number(params.max_rounds ?? 10) : 1;
    const job: Job = {
      id: nextId('J', state.jobs),
      kind,
      state: 'running',
      params,
      progress: {
        round: kind === 'explore' ? 1 : 0,
        max_rounds: maxRounds,
        phase: kind === 'scan' ? 'scanning' : kind === 'analyze' ? 'clarifying' : kind === 'verify' ? 'verifying' : 'exploring',
        agents:
          kind === 'explore'
            ? [{ role: 'explorer.gap', activity_key: 'starting', activity: 'Preparing the exploration window' }]
            : kind === 'analyze'
              ? [{ role: 'direction_clarifier', activity_key: 'clarifying', activity: 'Checking the direction against the clarification checklist' }]
              : [{ role: 'direction_clarifier', activity_key: 'scanning', activity: 'Scanning recent literature of the direction' }],
        points_added: 0,
        points_dropped: 0,
        spent: 0,
        budget: typeof params.budget === 'number' ? params.budget : null,
        open_questions: 0,
      },
      has_report: false,
      created_at: now(),
    };
    state.jobs.unshift(job);
    emit('job.created', job.id, { display_id: job.id, kind });
    return job;
  };

  // -- paper projects (docs/dev/WRITING.md) -------------------------------------------------------
  type PaperSuffix =
    | 'created'
    | 'status_changed'
    | 'outline_confirmed'
    | 'built'
    | 'word_exported'
    | 'reference_dismissed'
    | 'reference_accepted'
    | 'format_accepted'
    | 'review_accepted';
  const paperHistory = <S extends PaperSuffix>(p: MockPaper, type: S, data: EventDataByType[`paper.${S}`], actor: OrangeEvent['actor'] = WEB_USER) => {
    const event = emit(`paper.${type}`, p.detail.id, data, actor);
    p.detail.revision += 1;
    p.detail.updated_at = event.ts;
    p.detail.history = [...(p.detail.history ?? []), { seq: event.seq, ts: event.ts, type, actor, data }];
  };
  const setPaperStatus = (p: MockPaper, to: MockPaper['detail']['status'], action: string, reason?: string | null) => {
    const from = p.detail.status;
    if (to === 'cancelled' || to === 'archived') p.detail.status_before = from;
    p.detail.status = to;
    p.detail.actions = PAPER_ACTIONS[to];
    paperHistory(p, 'status_changed', { from, to, action, ...(reason ? { reason } : {}) });
  };
  const findPaper = (raw: string): MockPaper | undefined => {
    const m = /^([A-Za-z]{1,3})0*(\d+)$/.exec(decodeURIComponent(raw));
    const id = m ? `${m[1]!.toUpperCase()}${m[2]!.padStart(4, '0')}` : raw;
    return state.papers.find((x) => x.detail.id === id);
  };
  const paperMissing = (raw: string) => error(404, 'papers.not_found', `There is no paper ${raw}.`, { paper: raw });
  const AI_NAME = /^(orange|chatgpt|claude|gemini|gpt[-\s]?\d.*|.*\b(ai|llm|bot)\b.*)$/i;
  const paperBusy = (p: MockPaper) =>
    state.jobs.find((j) => (j.kind === 'write' || j.kind === 'review') && j.params?.paper_id === p.detail.id && ACTIVE_JOB_STATES.includes(j.state));
  const citeSupportBusy = (p: MockPaper) =>
    state.jobs.find((j) => j.kind === 'cite_support' && j.params?.paper_id === p.detail.id && ACTIVE_JOB_STATES.includes(j.state));

  // -- the reference library (docs/dev/REFERENCES.md) ------------------------------------------
  const findReference = (ck: string) => state.references.find((e) => e.citekey === ck);
  const referenceMissing = (ck: string) =>
    error(404, 'literature.entry_not_found', `There is no library entry ${ck}.`, { citekey: ck });
  const touchReference = (e: ReferenceEntry) => {
    e.revision += 1;
    e.updated_at = now();
  };
  /** A citekey like the core's: first author's family name + year + first title word. */
  const makeCitekey = (title: string, authors: string[], year: number | null | undefined) => {
    const family = (authors[0] ?? 'anon').split(/\s+/).pop()!.toLowerCase().replace(/[^a-z]/g, '') || 'anon';
    const word = title.toLowerCase().split(/\s+/).find((w) => w.length > 3)?.replace(/[^a-z]/g, '') ?? 'work';
    const base = `${family}${year ?? ''}${word}`;
    let key = base;
    for (let i = 0; findReference(key); i += 1) key = `${base}${String.fromCharCode(97 + i)}`;
    return key;
  };
  const retractionReport = (citekeys: string[] | null, force: boolean): RetractionReport => {
    const report: RetractionReport = { checked: [], skipped_fresh: [], no_doi: [], missing: [], newly_retracted: [], retracted: [], unretracted: [], unknown: [], concerns: [], errors: [], offline: false };
    const ts = now();
    for (const ck of citekeys ?? state.references.map((e) => e.citekey)) {
      const e = findReference(ck);
      if (!e) report.missing.push(ck);
      else if (!e.retraction_checkable) report.no_doi.push(ck);
      else if (e.retraction_fresh && !force) report.skipped_fresh.push(ck);
      else {
        report.checked.push(ck);
        if (e.retracted) report.retracted.push(ck);
        e.retraction = { checked_at: ts, status: e.retracted ? 'retracted' : 'not_retracted', via: 'crossref', concern: false, error: null };
        e.retraction_checked_at = ts;
        e.retraction_fresh = true;
        touchReference(e);
      }
    }
    if (report.checked.length > 0) emit('reference.retractions_checked', null, { checked: report.checked.length, newly_retracted: [] }, WEB_USER);
    return report;
  };

  const verifyOfflineReason = (): 'demo' | 'external_search_off' | null =>
    !state.updates.canCheck ? 'demo' : state.config.literature?.external_search === 'off' ? 'external_search_off' : null;

  const handleReferences = (method: string, sub: string, query: URLSearchParams, body: unknown): Response | null => {
    let m: RegExpMatchArray | null;
    if (sub === '/references' && method === 'GET') {
      const status = query.get('status');
      const items = state.references.filter(
        (e) => !status || (status === 'citable' ? e.citable : status === 'unverified' ? e.status === 'unverified' : e.status === 'retracted'),
      );
      return json({ items, counts: referenceCounts(state.references), offline_reason: verifyOfflineReason() });
    }
    if (sub === '/references' && method === 'POST') {
      const b = body as { text?: string; authors?: string[]; year?: number; citekey?: string; allow_unverified?: boolean };
      const text = (b.text ?? '').trim();
      if (!text) return error(422, 'references.invalid_input', 'Give an identifier or a title.', {});
      // `10.9999/…` and titles starting with "unknown" model works no literature service knows
      const unknown = /^(doi:)?10\.9999\//i.test(text) || /^unknown/i.test(text);
      if (unknown && !b.allow_unverified) {
        return error(422, 'references.not_verified', 'The work could not be verified.', {
          exists: false,
          issues: ['not_found'],
          issue_details: [{ code: 'not_found', blocking: true, details: { identifier: text } }],
          candidates: [{ key: 'doi:10.1016/j.jcp.2018.10.045', title: 'Physics-informed neural networks', year: 2019, authors: ['Maziar Raissi'] }],
        });
      }
      const doi = /^(?:doi:)?(10\.\d{4,9}\/\S+)$/i.exec(text)?.[1]?.toLowerCase() ?? null;
      const arxiv = /^arxiv:(\S+)$/i.exec(text)?.[1] ?? null;
      const key = doi ? `doi:${doi}` : arxiv ? `arxiv:${arxiv}` : null;
      const existing = key ? state.references.find((e) => e.key === key) : undefined;
      if (existing) return json({ entry: existing, created: false, verification: null });
      const title = doi || arxiv ? `A work with ${key}` : text;
      const authors = b.authors && b.authors.length > 0 ? b.authors : ['Ada Lovelace'];
      const year = b.year ?? 2024;
      if (b.citekey && findReference(b.citekey)) {
        return error(409, 'literature.library_conflict', `The citation key ${b.citekey} is taken.`, { citekey: b.citekey });
      }
      const e = referenceEntry({
        citekey: b.citekey || makeCitekey(title, authors, year),
        key: unknown ? null : key ?? `openalex:W${seq}`,
        title,
        authors,
        year,
        doi,
        arxiv,
        status: unknown ? 'unverified' : 'verified',
        verified: !unknown,
        citable: !unknown,
        method: unknown ? 'none' : doi ? 'doi' : arxiv ? 'arxiv' : 'crossref',
        retraction_checkable: Boolean(doi),
        retraction_checked_at: doi ? now() : null,
        added_at: now(),
        updated_at: now(),
      });
      state.references.push(e);
      emit('reference.added', e.citekey, { citekey: e.citekey, key: e.key, verified: e.verified, method: e.method }, WEB_USER);
      return json({ entry: e, created: true, verification: null }, 201);
    }
    if (sub === '/references:from-points' && method === 'POST') {
      const b = body as { points: string[] };
      const unknownPoint = b.points.find((id) => !state.points.some((p) => p.id === id));
      if (unknownPoint) return error(404, 'point.not_found', `research point ${unknownPoint} does not exist`, { point_id: unknownPoint });
      const rows = new Map<string, { key: string; title: string; points: string[]; outcome: string; citekey?: string; issues?: string[] }>();
      for (const pid of b.points) {
        const point = state.points.find((p) => p.id === pid)!;
        for (const w of point.closest_work) {
          const row = rows.get(w.key);
          if (row) {
            row.points.push(pid);
            continue;
          }
          const existing = state.references.find((e) => e.key === w.key);
          if (existing) {
            rows.set(w.key, { key: w.key, title: w.title, points: [pid], outcome: 'already', citekey: existing.citekey });
          } else if (!w.verified) {
            rows.set(w.key, { key: w.key, title: w.title, points: [pid], outcome: 'not_verified', issues: ['not_found'] });
          } else {
            const doi = w.key.startsWith('doi:') ? w.key.slice(4) : null;
            const arxiv = w.key.startsWith('arxiv:') ? w.key.slice(6) : null;
            const e = referenceEntry({
              citekey: makeCitekey(w.title, ['Mock'], w.year),
              key: w.key,
              title: w.title,
              authors: ['Mock Author'],
              year: w.year ?? null,
              venue: w.venue ?? null,
              doi,
              arxiv,
              method: doi ? 'doi' : 'arxiv',
              retraction_checkable: Boolean(doi),
              retraction_checked_at: doi ? now() : null,
              added_at: now(),
              updated_at: now(),
            });
            state.references.push(e);
            emit('reference.added', e.citekey, { citekey: e.citekey, key: e.key, verified: true, method: e.method, points: [pid] }, WEB_USER);
            rows.set(w.key, { key: w.key, title: w.title, points: [pid], outcome: 'added', citekey: e.citekey });
          }
        }
      }
      return json({ items: [...rows.values()] });
    }
    if (sub === '/references:import-preview' && method === 'POST') {
      const b = (body ?? {}) as { content_base64?: string };
      const parsed = mockParseReferenceImport(b.content_base64 ?? '', state.references);
      if ('error' in parsed) return parsed.error;
      return json(parsed.preview);
    }
    if (sub === '/references:import' && method === 'POST') {
      const b = (body ?? {}) as { content_base64?: string; sha256?: string; entries?: number[] };
      const parsed = mockParseReferenceImport(b.content_base64 ?? '', state.references);
      if ('error' in parsed) return parsed.error;
      if (parsed.preview.sha256 !== b.sha256) {
        return error(409, 'references.import_changed', 'The file changed since preview.');
      }
      const wanted = b.entries ? new Set(b.entries) : null;
      const itemsOut: { index: number; outcome: 'added' | 'already' | 'invalid'; citekey?: string }[] = [];
      const addedKeys: string[] = [];
      for (const item of parsed.preview.items) {
        if (wanted && !wanted.has(item.index)) continue;
        if (item.status === 'invalid') {
          itemsOut.push({ index: item.index, outcome: 'invalid' });
          continue;
        }
        if (item.status === 'duplicate') {
          itemsOut.push({
            index: item.index,
            outcome: 'already',
            ...(item.duplicate?.citekey ? { citekey: item.duplicate.citekey } : {}),
          });
          continue;
        }
        const base = `imp${item.year ?? '0000'}${item.index}`;
        let ck = base;
        let suffix = 1;
        while (state.references.some((r) => r.citekey.toLowerCase() === ck.toLowerCase())) {
          ck = `${base}_${suffix++}`;
        }
        const created = referenceEntry({
          citekey: ck,
          key: item.doi ? `doi:${item.doi}` : item.arxiv ? `arxiv:${item.arxiv}` : null,
          title: item.title,
          authors: item.authors,
          authors_incomplete: item.authors_incomplete,
          year: item.year,
          venue: item.venue,
          volume: item.volume,
          issue: item.issue,
          pages: item.pages,
          language: item.language,
          type: item.type ?? 'document',
          doi: item.doi,
          arxiv: item.arxiv,
          pmid: item.pmid,
          imported: { format: parsed.preview.format },
          status: 'unverified',
          verified: false,
          citable: false,
          retracted: null,
          method: null,
          checked_at: null,
          retraction_checkable: Boolean(item.doi),
          added_at: now(),
          updated_at: now(),
        });
        state.references.push(created);
        addedKeys.push(ck);
        itemsOut.push({ index: item.index, outcome: 'added', citekey: ck });
      }
      if (addedKeys.length > 0) {
        emit(
          'reference.imported',
          null,
          {
            format: parsed.preview.format,
            sha256: parsed.preview.sha256,
            total: itemsOut.length,
            citekeys: addedKeys,
            duplicates: itemsOut.filter((i) => i.outcome === 'already').length,
            invalid: itemsOut.filter((i) => i.outcome === 'invalid').length,
          },
          WEB_USER,
        );
      }
      return json({
        format: parsed.preview.format,
        sha256: parsed.preview.sha256,
        added: addedKeys.length,
        items: itemsOut,
        offline_reason: verifyOfflineReason(),
      });
    }
    if (sub === '/references:verify' && method === 'POST') {
      const b = (body ?? {}) as { citekeys?: string[] };
      const keys = [...new Set(b.citekeys ?? [])];
      const out: VerifyReferenceItem[] = [];
      const verifiedKeys: string[] = [];
      const notVerifiedKeys: string[] = [];
      for (const ck of keys) {
        const ref = findReference(ck);
        if (!ref) {
          out.push({ citekey: ck, outcome: 'missing' });
          continue;
        }
        if (ref.retracted === true) {
          out.push({ citekey: ck, outcome: 'retracted' });
          continue;
        }
        if (ref.verified) {
          out.push({ citekey: ck, outcome: 'already' });
          continue;
        }
        if (ref.doi && !ref.doi.startsWith('10.9999/')) {
          Object.assign(ref, {
            verified: true,
            citable: true,
            status: 'verified',
            method: 'doi',
            checked_at: now(),
            issues: [],
            authors_incomplete: false,
          });
          touchReference(ref);
          verifiedKeys.push(ck);
          out.push({ citekey: ck, outcome: 'verified' });
        } else {
          Object.assign(ref, {
            verified: false,
            citable: false,
            status: 'unverified',
            method: 'none',
            issues: [{ code: 'not_found', blocking: true, details: { identifier: ref.doi || ref.title } }],
          });
          touchReference(ref);
          notVerifiedKeys.push(ck);
          out.push({ citekey: ck, outcome: 'not_verified', issues: ['not_found'] });
        }
      }
      if (verifiedKeys.length > 0 || notVerifiedKeys.length > 0) {
        emit('reference.verified', null, { verified: verifiedKeys, not_verified: notVerifiedKeys, not_checked: 0 }, WEB_USER);
      }
      return json({ items: out, offline: false });
    }
    if (sub === '/references:check-retractions' && method === 'POST') {
      const b = (body ?? {}) as { citekeys?: string[]; paper?: string; force?: boolean };
      let keys: string[] | null = b.citekeys && b.citekeys.length > 0 ? b.citekeys : null;
      if (b.paper) {
        const p = findPaper(b.paper);
        if (!p) return paperMissing(b.paper);
        keys = p.cite.cited;
      }
      return json(retractionReport(keys, Boolean(b.force)));
    }
    if (!(m = sub.match(/^\/references\/([^/]+)(\/[a-z]+)?$/))) return null;
    const ck = decodeURIComponent(m[1]!);
    const e = findReference(ck);
    if (!e) return referenceMissing(ck);
    const rest = m[2] ?? '';
    if (rest === '' && method === 'GET') return json(e);
    if (rest === '' && method === 'DELETE') {
      state.references = state.references.filter((x) => x !== e);
      emit('reference.removed', ck, { citekey: ck, key: e.key }, WEB_USER);
      return new Response(null, { status: 204 });
    }
    if (rest === '/confirm' && method === 'POST') {
      const b = body as { note: string; revision?: number };
      if (b.revision !== undefined && b.revision !== e.revision) {
        return error(409, 'conflict', 'Changed elsewhere', { expected: b.revision, actual: e.revision });
      }
      if (e.verified) return error(409, 'references.already_verified', `${ck} is already verified.`, { citekey: ck });
      Object.assign(e, { verified: true, citable: e.retracted !== true, status: 'verified', method: 'manual', note: b.note, issues: [] });
      touchReference(e);
      emit('reference.confirmed', ck, { citekey: ck, key: e.key, note: b.note }, WEB_USER);
      return json(e);
    }
    if (rest === '/fulltext' && method === 'POST') {
      if (e.retracted === true) {
        return error(409, 'references.fulltext_retracted', `${ck} is retracted; its full text is not fetched.`, { citekey: ck });
      }
      if (!e.arxiv && !e.oa_pdf_url) {
        return error(404, 'references.no_open_access', `No open-access full text is known for ${ck}.`, { citekey: ck, reason: 'none' });
      }
      const fulltext = {
        origin: e.arxiv ? ('arxiv_source' as const) : ('oa_pdf' as const),
        parsed: `references/parsed/${ck}.md`,
        pdf: e.arxiv ? null : `references/pdf/${ck}.pdf`,
        source_dir: e.arxiv ? `references/parsed/${ck}.source` : null,
        chars: 4200,
        hidden_removed: {},
        fetched_at: now(),
      };
      Object.assign(e, { fulltext, fulltext_available: true });
      MOCK_FULLTEXTS[ck] ??= `# ${e.title}\n\nFull text fetched in the mock backend.\n`;
      touchReference(e);
      emit('reference.fulltext_fetched', ck, { citekey: ck, key: e.key, origin: fulltext.origin, chars: fulltext.chars }, WEB_USER);
      return json({ entry: e, fulltext });
    }
    if (rest === '/fulltext' && method === 'GET') {
      const text = e.fulltext_available ? MOCK_FULLTEXTS[ck] : undefined;
      if (text === undefined) return error(404, 'references.fulltext_not_found', `No full text of ${ck} was fetched.`, { citekey: ck });
      return json({ citekey: ck, path: `references/parsed/${ck}.md`, text, truncated: false, origin: e.fulltext?.origin ?? null });
    }
    return null;
  };

  const handlePapers = (method: string, sub: string, query: URLSearchParams, body: unknown): Response | null => {
    let m: RegExpMatchArray | null;
    if (sub === '/papers' && method === 'GET') {
      const all = query.get('all') === 'true';
      return json({ items: state.papers.filter((p) => all || p.detail.status !== 'archived').map((p) => p.detail) });
    }
    if (sub === '/papers' && method === 'POST') {
      const b = body as { title?: string; type?: string; paper_language?: string; venue?: string | null; template?: string | null; points?: string[]; authors?: { name: string }[] };
      if (!b?.title?.trim()) return error(422, 'validation_failed', 'title is required', { fields: ['title'] });
      const ai = (b.authors ?? []).find((a) => AI_NAME.test(a.name.trim()));
      if (ai) return error(422, 'papers.ai_author_forbidden', `${ai.name} is not a person`, { name: ai.name, reason: 'ai_system' });
      const unknown = (b.points ?? []).find((id) => !state.points.some((x) => x.id === id));
      if (unknown) return error(404, 'point.not_found', `research point ${unknown} does not exist`, { point_id: unknown });
      const n = state.papers.reduce((mx, x) => Math.max(mx, Number(x.detail.id.slice(1)) || 0), 0) + 1;
      const id = `W${String(n).padStart(4, '0')}`;
      const venue = b.venue || null;
      const dir = venue ? `papers/${id}-${venue.split('/').pop()}` : `papers/${id}`;
      const ts = now();
      const names = b.type === 'survey' ? ['abstract', 'introduction', 'scope', 'taxonomy', 'discussion', 'conclusion'] : ['abstract', 'introduction', 'related-work', 'method', 'experiments', 'conclusion'];
      const paper: MockPaper = {
        detail: {
          id,
          dir,
          title: b.title.trim(),
          type: (b.type as MockPaper['detail']['type']) ?? 'empirical',
          paper_language: b.paper_language ?? 'en',
          venue,
          template: b.template ? b.template : b.paper_language === 'zh-CN' ? 'article-zh-cn' : 'article-en',
          points: b.points ?? [],
          experiments: [],
          runs: [],
          authors: (b.authors ?? []).length,
          status: 'draft',
          status_before: null,
          review_round: 0,
          sections_written: [],
          ai_use_entries: 0,
          reference_proposals: [],
          last_build: null,
          last_word: null,
          last_review: null,
          review_waived: null,
          last_lint: null,
          last_cite_check: null,
          history: [],
          created_at: ts,
          updated_at: ts,
          revision: 0,
          toml: { title: b.title.trim(), authors: b.authors ?? [], sections: names },
          files: { 'paper.toml': true, 'outline.md': true, 'build/main.pdf': false },
          actions: PAPER_ACTIONS.draft,
        },
        // the scaffold `create` writes (headings and placeholders): nothing to confirm yet
        outline: scaffoldOutline(b.title.trim(), id, names),
        scaffold: scaffoldOutline(b.title.trim(), id, names),
        questionId: null,
        sections: names.map((name) => ({ name, kind: 'section' as const, file: `${dir}/sections/${name}.tex`, exists: true, written_by_orange: false, bytes: 30, sha256: `sha-${name}`, text: `% ${name}\n` })),
        gates: [...((b.authors ?? []).length === 0 ? [{ gate: 'authors' }] : []), { gate: 'build' }, { gate: 'review_missing' }],
        lint: { ok: true, files: [], findings: [], raw: [], keys_used: [] },
        cite: { ok: true, submittable: true, files: [], cited: [], bib_keys: [], findings: [], errors: 0, warnings: 0, todos: 0 },
        aiUse: { paper: id, file: `${dir}/ai-use.jsonl`, items: [], disclosure: { include: false, required: null, placements: ['dedicated_section'], in_paper: ['dedicated_section'], outside: [], recorded: false, needs_statement: false, text: '' }, submission_file: null },
        buildLog: null,
        reviews: [],
        citeSupport: {
          report: null,
          markdown: null,
          fresh: [],
          estimate: { pairs: 0, calls: 0, cached: 0, skipped: 0, cannot_check: {}, by_basis: { fulltext: 0, abstract: 0 } },
        },
      };
      state.papers.push(paper);
      paperHistory(paper, 'created', { display_id: paper.detail.id, title: paper.detail.title, venue, type: paper.detail.type });
      return json(paper.detail, 201);
    }
    if (!(m = sub.match(/^\/papers\/([^/:]+)(\/.*)?$/))) return null;
    const p = findPaper(m[1]!);
    if (!p) return paperMissing(decodeURIComponent(m[1]!));
    const rest = m[2] ?? '';
    const closed = p.detail.status === 'cancelled' || p.detail.status === 'archived';
    const invalid = (action: string, reason = 'not_allowed', extra: Record<string, unknown> = {}) =>
      error(409, 'papers.invalid_transition', `action ${action} is not allowed for a paper that is ${p.detail.status}`, { status: p.detail.status, action, reason, ...extra });
    if (rest === '' && method === 'GET') return json(p.detail);
    if (rest === '/gates' && method === 'GET') return json({ items: p.gates });
    if (rest === '/mark' && method === 'POST') {
      const b = body as { action: string; reason?: string; revision?: number };
      if (typeof b.revision === 'number' && b.revision !== p.detail.revision) {
        return error(409, 'conflict', `${p.detail.id} was changed elsewhere`, { expected_revision: b.revision, revision: p.detail.revision });
      }
      const action = b.action.replace(/-/g, '_') as MockPaper['detail']['actions'][number];
      if (!p.detail.actions.includes(action)) return invalid(action);
      if (action === 'mark_submittable') {
        if (p.gates.length > 0) return invalid(action, 'gates_failed', { failing: p.gates });
        setPaperStatus(p, 'submittable', action);
      } else if (action === 'confirm_outline') {
        if (!p.outline.trim() || p.outline === p.scaffold) return invalid(action, 'no_outline');
        paperHistory(p, 'outline_confirmed', { sha256: fakeSha(p.outline) });
        setPaperStatus(p, 'outline_confirmed', action);
      } else if (action === 'reopen') setPaperStatus(p, 'revising', action, b.reason);
      else if (action === 'cancel' || action === 'archive') setPaperStatus(p, action === 'cancel' ? 'cancelled' : 'archived', action, b.reason);
      else setPaperStatus(p, p.detail.status_before ?? 'draft', action);
      return json(p.detail);
    }
    if (rest === '/format' && method === 'PUT') {
      if (closed) return invalid('build');
      const b = body as PaperFormatRequest;
      if (b.toml_sha256 && b.toml_sha256 !== p.detail.toml_file_sha256) return error(409, 'conflict', 'paper.toml changed', { paper: p.detail.id });
      if (b.venue !== undefined) p.detail.venue = b.venue;
      if (b.template !== undefined) p.detail.template = b.template;
      if (b.page_limit !== undefined) p.detail.page_limit = { pages: b.page_limit, counts: b.page_limit ? (b.page_limit_counts ?? 'main_text') : null, own: b.page_limit !== null };
      if (b.short_title !== undefined) p.detail.toml = { ...p.detail.toml, format: { ...p.detail.toml?.format, short_title: b.short_title ?? undefined } };
      if (b.names !== undefined) {
        const setting = b.names ?? 'auto';
        p.detail.toml = { ...p.detail.toml, format: { ...p.detail.toml?.format, names: setting === 'auto' ? undefined : setting } };
        const blind = Boolean(p.detail.author_names?.blind);
        const names = { ...AUTHOR_NAMES, ...p.detail.author_names, setting, accepted: false, outdated: true };
        const omitted = setting === 'omit' || (setting === 'auto' && blind);
        p.detail.author_names = {
          ...names,
          case: omitted ? (setting === 'omit' ? 'omitted_own' : 'omitted_venue') : blind ? 'printed_blind' : 'printed',
          acknowledgements_left_out: omitted,
        };
      }
      p.detail.toml_file_sha256 = fakeSha(JSON.stringify(b));
      return json(p.detail);
    }
    if (rest === '/format/accept' && method === 'POST') {
      const b = body as AcceptPaperFormatRequest;
      if (b.revision != null && b.revision !== p.detail.revision) return error(409, 'conflict', 'the paper changed', { paper: p.detail.id });
      if (!p.gates.some((g) => g.gate === b.gate)) return error(409, 'papers.format_nothing_to_accept', 'nothing to accept', { gate: b.gate, reason: 'not_open' });
      const places = b.gate === 'not_anonymous' ? (p.detail.format?.places ?? []).filter((x) => x.blocking).map((x) => x.hash) : undefined;
      if (places) p.detail.format = { ...p.detail.format!, places: p.detail.format!.places!.map((x) => ({ ...x, accepted: x.accepted || x.blocking })) };
      else p.detail.author_names = { ...AUTHOR_NAMES, ...p.detail.author_names, accepted: true };
      p.gates = p.gates.filter((g) => g.gate !== b.gate);
      paperHistory(p, 'format_accepted', { gate: b.gate, reason: b.reason, ...(places ? { places } : {}) });
      if (places) p.detail.history!.at(-1)!.data = { gate: b.gate, reason: b.reason, places: places.length }; // the timeline counts them
      return json(p.detail);
    }
    if (rest === '/build' && method === 'POST') {
      if (closed) return invalid('build');
      const last = p.detail.last_build;
      const ok = p.lint.findings.length === 0 || Boolean(last?.ok);
      const issues = last?.issues ?? [];
      p.detail.last_build = {
        ...(last ?? { engine: 'texlive', program: 'pdflatex', template: 'article-en', bibliography: 'natbib', undefined_citations: 0, undefined_references: 0, errors: 0, warnings: 0, issues: [] }),
        ok,
        stage: ok ? 'done' : 'compile',
        pages: ok ? (last?.pages ?? 6) : null,
        at: now(),
      } as MockPaper['detail']['last_build'];
      if (!ok) p.detail.format = NO_BUILD_FACTS;
      else if (!p.detail.format?.pages)
        p.detail.format = {
          ...NO_BUILD_FACTS,
          verdict: 'no_venue',
          pages: { total: 6, main: 5, with_references: 6, text_end: 5, used: 0.5, used_percent: 50, columns: 1 },
          issues: [], more: 0, unchecked: [],
        };
      p.detail.files = { ...p.detail.files, 'build/main.pdf': ok };
      p.gates = p.gates.filter((g) => !['build', 'build_outdated'].includes(g.gate));
      paperHistory(p, 'built', { ok, stage: ok ? 'done' : 'compile', errors: 0, warnings: issues.length }, { kind: 'user', id: 'web' });
      return json({ ok, stage: ok ? 'done' : 'compile', paper: p.detail.id, pdf: ok ? `${p.detail.dir}/build/main.pdf` : null, pages: p.detail.last_build?.pages ?? null, errors: [], warnings: issues, log: `${p.detail.dir}/build/main.log` });
    }
    if (rest === '/word' && method === 'POST') {
      if (closed) return invalid('build');
      const b = (body ?? {}) as { csl?: string; reference_doc?: string; timeout_s?: number };
      const csl = b.csl || (p.detail.paper_language.startsWith('zh') ? 'gb7714-2015-numeric' : 'chicago-author-date');
      const referenceDoc = b.reference_doc ? 'custom' as const : 'default' as const;
      const at = now();
      const sha = fakeSha(`${p.detail.id}:${csl}:${referenceDoc}`);
      const last: PaperWordRecord = {
        ok: true,
        stage: 'done',
        file: `${p.detail.dir}/export/${p.detail.id}.docx`,
        sha256: sha,
        bytes: 12345,
        pandoc_version: '3.9.0.2',
        csl: b.csl?.includes('/') ? 'custom' : csl,
        reference_doc: referenceDoc,
        figure_converter: 'pdftocairo',
        sources_sha256: p.detail.last_build?.sources_sha256 ?? fakeSha(p.outline),
        equations: 2,
        figures: 1,
        tables: 1,
        cited: [],
        layout_ignored: 2,
        timed_out: false,
        duration_ms: 1200,
        errors: 0,
        warnings: 0,
        issues: [],
        at,
      };
      p.detail.last_word = last;
      p.detail.files = { ...p.detail.files, [`export/${p.detail.id}.docx`]: true };
      paperHistory(p, 'word_exported', { ok: true, stage: 'done', errors: 0, warnings: 0, csl: last.csl });
      return json({ ...last, paper: p.detail.id, errors: [], warnings: [] });
    }
    if (rest === '/word' && method === 'GET') {
      const last = p.detail.last_word;
      if (!last) return error(404, 'papers.not_found', `paper ${p.detail.id} has no Word report`, { paper: p.detail.id, reason: 'no_word' });
      const issues = last.issues ?? [];
      return json({ ...last, paper: p.detail.id, errors: issues.filter((issue) => issue.severity === 'error'), warnings: issues.filter((issue) => issue.severity === 'warning') });
    }
    if (rest === '/word/file' && method === 'GET') {
      return p.detail.last_word?.ok
        ? new Response('PK mock DOCX', { status: 200, headers: { 'Content-Type': 'application/vnd.openxmlformats-officedocument.wordprocessingml.document', 'Content-Disposition': `attachment; filename="${p.detail.id}.docx"`, 'X-Content-Type-Options': 'nosniff' } })
        : error(404, 'papers.not_found', `paper ${p.detail.id} has no Word export`, { paper: p.detail.id, reason: 'no_word' });
    }
    if (rest === '/build/log' && method === 'GET') {
      const log = p.buildRunning ? null : p.buildLog;
      return json({ paper: p.detail.id, file: `${p.detail.dir}/build/main.log`, stage: p.detail.last_build?.stage ?? null, ok: p.detail.last_build?.ok ?? null, log, bytes: log?.length ?? 0, truncated: false, running: Boolean(p.buildRunning) });
    }
    if (rest === '/pdf' && method === 'GET') {
      return p.detail.files['build/main.pdf']
        ? new Response('%PDF-1.5 mock', { status: 200, headers: { 'Content-Type': 'application/pdf' } })
        : error(404, 'papers.not_found', `paper ${p.detail.id} has no built PDF`, { paper: p.detail.id, reason: 'no_pdf' });
    }
    if (rest === '/lint-numbers' && method === 'POST') return json(p.lint);
    if (rest === '/cite-check' && method === 'POST') {
      const skip = (body as { recheck_retractions?: boolean } | null)?.recheck_retractions === false;
      return json(skip ? p.cite : { ...p.cite, retractions: retractionReport(p.cite.cited, false) });
    }
    if (rest === '/sections' && method === 'GET')
      return json({ items: p.sections.map(({ text: _text, link, ...s }) => (link ? { ...s, link: true, exists: false, bytes: null, sha256: null } : { ...s, link: false })) });
    if ((m = rest.match(/^\/sections\/([^/]+)$/)) && method === 'GET') {
      const sec = p.sections.find((x) => x.name === decodeURIComponent(m![1]!));
      if (!sec) return error(422, 'papers.section_invalid', 'not a section of this paper', { section: decodeURIComponent(m[1]!), reason: 'unknown' });
      if (sec.link) return error(422, 'papers.file_link', `sections/${sec.name}.tex is a link`, { paper: p.detail.id, file: `sections/${sec.name}.tex`, reason: 'link' });
      const { link: _link, ...shown } = sec;
      return json({ ...shown, paper: p.detail.id, truncated: false });
    }
    if (rest === '/ai-use' && method === 'GET') return json(p.aiUse);
    if (rest === '/outline' && method === 'GET') return json(outlineView(p));
    if (rest === '/outline' && method === 'PUT') {
      const b = body as { markdown: string; sha256: string };
      if (!['draft', 'outline_pending'].includes(p.detail.status)) return error(409, 'papers.outline_not_pending', 'the outline is confirmed', { paper: p.detail.id, status: p.detail.status });
      if (b.sha256 !== fakeSha(p.outline)) return error(409, 'conflict', 'outline.md changed since it was read', { expected_sha256: b.sha256 });
      p.outline = b.markdown.endsWith('\n') || !b.markdown ? b.markdown : `${b.markdown}\n`;
      return json(outlineView(p));
    }
    if (rest === '/outline' && method === 'POST') {
      const b = body as { action: 'confirm' | 'revise'; note?: string };
      const q = p.questionId ? state.questions.find((x) => x.id === p.questionId && x.status === 'open') : undefined;
      if (q) {
        const option = b.action === 'confirm' ? 0 : 1;
        const text = b.note ? `${q.options[option]} — ${b.note}` : q.options[option]!;
        Object.assign(q, { status: 'answered', answer: text, option_index: option, answered_at: now() });
        emit('question.answered', q.id, { answer: text, answered_by: 'user', job_ids: q.job_id ? [q.job_id] : [], blocking: q.blocking }, WEB_USER);
        p.questionId = null;
      } else if (b.action === 'revise' || !['draft', 'outline_pending'].includes(p.detail.status)) {
        return error(409, 'papers.outline_not_pending', 'no outline waits for confirmation (start a writing job to revise it)', { paper: p.detail.id, status: p.detail.status });
      }
      if (b.action === 'confirm') {
        if (!q && (!p.outline.trim() || p.outline === p.scaffold)) return invalid('confirm_outline', 'no_outline');
        paperHistory(p, 'outline_confirmed', { sha256: fakeSha(p.outline) });
        setPaperStatus(p, 'outline_confirmed', 'confirm_outline');
      }
      return json({ ...outlineView(p), answered_question: q?.id ?? null });
    }
    if (rest === '/references' && method === 'GET') {
      const all = query.get('all') === 'true';
      return json({ items: p.detail.reference_proposals.filter((r) => all || r.status === 'pending') });
    }
    if ((m = rest.match(/^\/references\/([^/]+)\/(accept|dismiss)$/)) && method === 'POST') {
      const rid = decodeURIComponent(m[1]!);
      const r = p.detail.reference_proposals.find((x) => x.id === rid);
      if (!r) return error(404, 'papers.reference_proposal_not_found', `no proposed reference ${rid}`, { paper: p.detail.id, proposal: rid });
      if (r.status !== 'pending') return error(409, 'papers.reference_proposal_closed', `${rid} was already ${r.status}`, { paper: p.detail.id, proposal: rid, status: r.status });
      if (m[2] === 'dismiss') {
        r.status = 'dismissed';
        paperHistory(p, 'reference_dismissed', { proposal_id: rid });
        return json({ proposal: rid, status: 'dismissed' });
      }
      const n = (body as { candidate?: number })?.candidate ?? 1;
      const c = r.candidates[n - 1];
      if (!c) return error(404, 'papers.reference_proposal_not_found', `${rid} has no candidate ${n}`, { paper: p.detail.id, proposal: rid, candidate: n });
      const citekey = `${(c.authors?.[0] ?? 'anon').split(',')[0]!.toLowerCase()}${c.year ?? ''}`;
      Object.assign(r, { status: 'accepted', citekey, accepted: n });
      paperHistory(p, 'reference_accepted', { proposal_id: rid, citekey });
      return json({ proposal: rid, citekey, key: c.key, citable: true });
    }
    if ((rest === '/write' || rest === '/review') && method === 'POST') {
      const kind = rest === '/write' ? 'write' : 'review';
      if (closed || (kind === 'write' && p.detail.status === 'reviewing')) return invalid(kind === 'write' ? 'write_section' : 'start_review');
      if (kind === 'review' && ['draft', 'outline_pending', 'submittable'].includes(p.detail.status)) return invalid('start_review');
      const busy = paperBusy(p);
      if (busy) {
        return error(409, busy.kind === 'write' ? 'papers.writing_running' : 'papers.review_running', `a ${busy.kind} job of ${p.detail.id} is active`, { paper: p.detail.id, job_id: busy.id });
      }
      const job = newJob(kind, { paper_id: p.detail.id, ...((body as Record<string, unknown>) ?? {}) });
      const wanted = (body as { sections?: string[] } | null)?.sections;
      const last = p.detail.last_review;
      job.progress = {
        ...job.progress!,
        phase: kind === 'write' ? 'outlining' : 'reviewing',
        agents: [],
        paper_id: p.detail.id,
        ...(kind === 'write'
          ? { sections_total: wanted?.length || p.sections.length, sections_done: 0 }
          : { review_round: last?.round ?? null, open_blockers: last ? last.open_blockers.filter((x) => !last.accepted.includes(x)).length : 0 }),
      };
      return json(job, 202);
    }
    if (rest === '/cite-support' && method === 'GET') {
      const refresh = query.get('refresh') === 'true';
      const base = p.citeSupport;
      const estimate = base.estimate
        ? refresh
          ? { ...base.estimate, calls: base.estimate.calls + base.estimate.cached, cached: 0 }
          : base.estimate
        : null;
      return json({ ...base, estimate });
    }
    if (rest === '/cite-support' && method === 'POST') {
      if (closed) return invalid('cite_support');
      const busy = citeSupportBusy(p);
      if (busy) {
        return error(409, 'papers.cite_support_running', `a citation support check of ${p.detail.id} is already active`, {
          paper: p.detail.id,
          job_id: busy.id,
        });
      }
      const req = (body as Record<string, unknown> | null) ?? {};
      const job = newJob('cite_support', { paper_id: p.detail.id, ...req });
      job.progress = {
        ...job.progress!,
        phase: 'checking_support',
        agents: [],
        paper_id: p.detail.id,
        pairs_total: p.citeSupport.estimate?.pairs ?? 0,
        pairs_done: 0,
      };
      return json(job, 202);
    }
    if (rest === '/reviews' && method === 'GET') {
      return json({ items: roundSummaries(p), last_review: p.detail.last_review ?? null, review_waived: p.detail.review_waived ?? null });
    }
    if ((m = rest.match(/^\/reviews\/([^/]+)$/)) && method === 'GET') {
      const wanted = m[1] === 'latest' ? p.reviews.at(-1)?.round : Number(m[1]);
      const r = p.reviews.find((x) => x.round === wanted);
      if (!r) return error(404, 'papers.review_not_found', `paper ${p.detail.id} has no review round ${m[1]}`, { paper: p.detail.id, round: m[1] });
      const accepted = p.detail.last_review?.round === r.round ? p.detail.last_review.accepted : [];
      return json({ ...r, accepted });
    }
    if (rest === '/review/accept' && method === 'POST') {
      const b = body as { reason: string; items?: string[] };
      const last = p.detail.last_review;
      if (!last) {
        if (p.detail.review_waived) return error(409, 'papers.review_nothing_to_accept', 'the self-check is already waived', { paper: p.detail.id });
        p.detail.review_waived = { reason: b.reason, at: now() };
        p.gates = p.gates.filter((g) => g.gate !== 'review_missing');
        paperHistory(p, 'review_accepted', { round: 0, reason: b.reason, items: [] });
      } else {
        const open = last.open_blockers.filter((x) => !last.accepted.includes(x));
        const outdated = p.gates.some((g) => g.gate === 'review_outdated');
        if (open.length === 0 && !outdated) return error(409, 'papers.review_nothing_to_accept', `review round ${last.round} has no open blocker`, { round: last.round });
        const notOpen = (b.items ?? []).find((x) => !open.includes(x));
        if (notOpen) return error(404, 'papers.review_item_not_found', `${notOpen} is not an open blocker of review round ${last.round}`, { item: notOpen, round: last.round, open: open.join(', ') });
        // with items: exactly those blockers; without: all open ones and the round for the current text
        const chosen = b.items ?? open;
        p.detail.last_review = { ...last, accepted: [...last.accepted, ...chosen], accepted_reason: b.reason };
        p.gates = p.gates.filter((g) => g.gate !== 'review_blockers' && (b.items ? true : g.gate !== 'review_outdated'));
        paperHistory(p, 'review_accepted', { round: last.round, reason: b.reason, items: chosen });
      }
      return json({ ...p.detail, gates: p.gates });
    }
    return null;
  };

  // -- AG-UI chat (scripted) ---------------------------------------------------------------------
  const chat = (body: {
    threadId?: string;
    runId?: string;
    messages?: { role: string; content?: unknown; toolCallId?: string }[];
    resume?: { interruptId: string; status: string; payload?: { approved?: boolean; editedArgs?: Record<string, unknown> } }[];
  }) => {
    const threadId = body.threadId ?? 'thread';
    const runId = body.runId ?? 'run';
    const msgs = body.messages ?? [];
    const last = msgs[msgs.length - 1];
    chatSkills.beginRun(threadId);
    const events: Record<string, unknown>[] = [{ type: 'RUN_STARTED', threadId, runId }];
    let interrupt: Record<string, unknown> | null = null;
    const text = (id: string, content: string) => {
      events.push({ type: 'TEXT_MESSAGE_START', messageId: id, role: 'assistant' });
      for (const chunk of content.match(/.{1,24}(\s|$)/g) ?? [content]) events.push({ type: 'TEXT_MESSAGE_CONTENT', messageId: id, delta: chunk });
      events.push({ type: 'TEXT_MESSAGE_END', messageId: id });
    };
    const pending: string[] = [];
    const lastText = typeof last?.content === 'string' ? last.content : '';
    if (body.resume?.length) {
      // Tool approval answered (notes §6.2): run or refuse the tool.
      const approved = body.resume[0]?.payload?.approved === true;
      text(`m-${runId}-r`, approved ? 'Done — P0009 is archived. You can restore it from the board.' : 'Understood, I left P0009 as it is.');
    } else if (last?.role === 'tool') {
      text(`m-${runId}-a`, `Thanks — noted **${String(last.content)}**. I will focus the next exploration round on that and report back in the inbox.`);
    } else if (/\barchive\b/i.test(lastText)) {
      const m1 = `m-${runId}-1`;
      text(m1, 'P0009 is below the bar for every target. I can archive it.');
      const tc = `call-archive-${runId}`;
      events.push({ type: 'TOOL_CALL_START', toolCallId: tc, toolCallName: 'archive_point', parentMessageId: m1 });
      events.push({ type: 'TOOL_CALL_ARGS', toolCallId: tc, delta: '{"id":"P0009"}' });
      events.push({ type: 'TOOL_CALL_END', toolCallId: tc });
      interrupt = {
        id: `int-${tc}`,
        reason: 'tool_call',
        message: 'Approve archive_point({"id":"P0009"})?',
        toolCallId: tc,
        responseSchema: { type: 'object', properties: { approved: { type: 'boolean' } }, required: ['approved'] },
      };
    } else if (/\bask me before you explore\b/i.test(lastText)) {
      const tc = `call-explore-${runId}`;
      const args = '{"hours":4}';
      events.push({ type: 'TOOL_CALL_START', toolCallId: tc, toolCallName: 'start_exploration', parentMessageId: `m-${runId}-1` });
      events.push({ type: 'TOOL_CALL_ARGS', toolCallId: tc, delta: args });
      events.push({ type: 'TOOL_CALL_END', toolCallId: tc });
      interrupt = {
        id: `int-${tc}`,
        reason: 'tool_call',
        message: `Approve start_exploration(${args})?`,
        toolCallId: tc,
        responseSchema: { type: 'object', properties: { approved: { type: 'boolean' }, editedArgs: { type: 'object' } }, required: ['approved'] },
      };
    } else if (/\bexplore\b/i.test(lastText)) {
      // start_exploration: the result names a running job, so the chat shows a job card
      const m1 = `m-${runId}-1`;
      text(m1, 'Starting an exploration round for this direction.');
      const tc = `call-explore-${runId}`;
      const jobId = chatSkills.runningExploreId();
      const params = { hours: 8, budget: 50, max_rounds: 10, depth: 'standard' };
      events.push({ type: 'TOOL_CALL_START', toolCallId: tc, toolCallName: 'start_exploration', parentMessageId: m1 });
      events.push({ type: 'TOOL_CALL_ARGS', toolCallId: tc, delta: JSON.stringify(params) });
      events.push({ type: 'TOOL_CALL_END', toolCallId: tc });
      events.push({
        type: 'TOOL_CALL_RESULT',
        messageId: `m-${runId}-r`,
        toolCallId: tc,
        content: JSON.stringify({ started: true, job_id: jobId, params, effective: params }),
        role: 'tool',
      });
      text(`m-${runId}-2`, 'The exploration is running. Follow its rounds and agents in the exploration panel.');
    } else {
      const m1 = `m-${runId}-1`;
      text(m1, 'Let me look at the current research points first.');
      const tc = `call-list-${runId}`;
      events.push({ type: 'TOOL_CALL_START', toolCallId: tc, toolCallName: 'list_points', parentMessageId: m1 });
      events.push({ type: 'TOOL_CALL_ARGS', toolCallId: tc, delta: '{"status":"verified"}' });
      events.push({ type: 'TOOL_CALL_END', toolCallId: tc });
      events.push({ type: 'TOOL_CALL_RESULT', messageId: `m-${runId}-r`, toolCallId: tc, content: '[{"id":"P0001","title":"Physics-consistent neural operator…"}]', role: 'tool' });
      const m2 = `m-${runId}-2`;
      text(m2, 'P0001 is verified by reasoning only. Before I plan the next step I need one decision from you.');
      const ask = `call-ask-${runId}`;
      const args = JSON.stringify({
        questions: [
          {
            header: 'Next step',
            question: 'How should P0001 be strengthened?',
            options: [{ label: 'Run the 3-seed MVE', description: '≈2 GPU hours' }, { label: 'Deepen the literature check' }],
            multi_select: false,
          },
        ],
      });
      events.push({ type: 'TOOL_CALL_START', toolCallId: ask, toolCallName: 'ask_user_question', parentMessageId: m2 });
      events.push({ type: 'TOOL_CALL_ARGS', toolCallId: ask, delta: args });
      events.push({ type: 'TOOL_CALL_END', toolCallId: ask });
      pending.push(ask);
    }
    const outcome = interrupt
      ? { type: 'interrupt', interrupts: [interrupt] }
      : pending.length
        ? { type: 'success', pendingToolCallIds: pending }
        : { type: 'success' };
    events.push({ type: 'RUN_FINISHED', threadId, runId, outcome });
    chatSkills.recordRun(threadId, msgs as never, events, outcome as never);
    chatSkills.endRun(threadId);
    const encoder = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const e of events) controller.enqueue(encoder.encode(`data: ${JSON.stringify({ ...e, timestamp: Date.now() })}\n\n`));
        controller.close();
      },
    });
    return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } });
  };

  // -- provider discovery, repricing & routing helpers -------------------------------------------
  const providerModelPrice = (p: ProviderInfo, modelId: string) => {
    const usdToCny = state.config.budget?.usd_to_cny ?? 7.2;
    const userPrice = p.model_prices?.[modelId];
    if (userPrice) {
      const scale = userPrice.currency === 'CNY' ? 1 / usdToCny : 1;
      return {
        input: userPrice.input * scale,
        output: userPrice.output * scale,
        cache_read: userPrice.cache_read != null ? userPrice.cache_read * scale : null,
        cache_write: userPrice.cache_write != null ? userPrice.cache_write * scale : null,
        source: 'user' as PriceSource,
      };
    }
    if (p.local) {
      return { input: 0, output: 0, cache_read: null, cache_write: null, source: 'local' as PriceSource };
    }
    const factor = p.price_multiplier ?? 1;
    const ref = MOCK_REF_PRICES[modelId];
    if (ref) {
      return {
        input: ref.input * factor,
        output: ref.output * factor,
        cache_read: null,
        cache_write: null,
        source: (p.preset ? 'catalog' : 'reference') as PriceSource,
      };
    }
    if (factor === 0) {
      return { input: 0, output: 0, cache_read: null, cache_write: null, source: 'user' as PriceSource };
    }
    return { input: null, output: null, cache_read: null, cache_write: null, source: 'unknown' as PriceSource };
  };

  const discoverIds = (p: ProviderInfo): string[] => {
    if (state.providerModelCatalog[p.id]) return [...state.providerModelCatalog[p.id]!];
    if (p.preset) return state.models.filter((m) => m.provider === p.id).map((m) => m.id.slice(p.id.length + 1));
    return ['claude-sonnet-4-5', 'gpt-4o-mini', 'custom-foo-1'];
  };

  const routingView = () => {
    const byId = new Map(state.providers.map((p) => [p.id, p]));
    const roles = state.routing.roles.map((r) => {
      const baseWarnings = (r.warnings ?? []).filter((w) => w.code !== 'models.warning.price_unknown');
      const nextWarnings = [...baseWarnings];
      if (r.model) {
        const sep = r.model.indexOf(':');
        if (sep > 0) {
          const pid = r.model.slice(0, sep);
          const mid = r.model.slice(sep + 1);
          const p = byId.get(pid);
          if (p && p.configured && !p.local) {
            const pr = providerModelPrice(p, mid);
            if (pr.input === null || pr.output === null) {
              nextWarnings.push({
                code: 'models.warning.price_unknown',
                ref: r.model,
                details: {
                  model: r.model,
                  provider: pid,
                  command: `orange provider price ${pid} ${mid} --input X --output Y`,
                },
              });
            }
          }
        }
      }
      return { ...r, warnings: nextWarnings };
    });
    return { ...state.routing, roles, providers: state.providers };
  };

  // -- request router ------------------------------------------------------------------------------
  const handle = (method: string, path: string, query: URLSearchParams, body: unknown): Response => {
    const ws = `/workspaces/${fx.WS_ID}`;
    let m: RegExpMatchArray | null;

    if (path === '/version') return json({ name: 'orange', version: '0.1.0-mock', api_version: SUPPORTED_API_VERSION, min_client_version: '0.1.0' });
    if (path === '/auth/session' && method === 'POST') {
      const code = (body as { code?: string })?.code;
      if (code === 'expired' || code === 'used') {
        if (code === 'expired') session = false;
        return error(401, 'auth.invalid_code', 'The code was already used.');
      }
      session = true;
      return new Response(null, { status: 204 });
    }
    if (path === '/auth/session' && method === 'DELETE') {
      session = false;
      return new Response(null, { status: 204 });
    }
    if (!session) return error(401, 'auth.required', 'No session');
    if (path === '/jobs/orphaned' && method === 'GET') return json({ items: orphans });
    if ((m = path.match(/^\/jobs\/orphaned\/([^/]+)\/([^/]+)\/(resume|abandon)$/)) && method === 'POST') {
      const entry = orphans.find((o) => o.workspace_id === decodeURIComponent(m![1]!) && o.job_id === decodeURIComponent(m![2]!));
      if (!entry) return error(404, 'jobs.orphan_not_found', 'No interrupted job with this id is waiting for a decision.');
      entry.decision = m[3] as 'resume' | 'abandon';
      return json(entry);
    }
    if (path === '/workspaces' && method === 'GET') return json({ items: state.workspaces });
    if (path === '/workspaces' && method === 'POST') return json(state.workspaces[0] ?? clone(fx.workspaces[0]!));
    if ((m = path.match(/^\/workspaces\/([^/]+)$/)) && method === 'DELETE') {
      const id = decodeURIComponent(m[1]!);
      const idx = state.workspaces.findIndex((w) => w.id === id);
      if (idx === -1) return error(404, 'workspace.not_found', 'No Orange workspace was found there.', { workspace_id: id });
      const target = state.workspaces[idx]!;
      const expectedPath = query.get('path');
      if (expectedPath !== null && expectedPath !== target.path) {
        return error(409, 'workspace.path_changed', `This project's folder is now ${target.path}.`, {
          workspace_id: id,
          expected_path: expectedPath,
          path: target.path,
        });
      }
      const cancelJobs = query.get('cancel_jobs') === 'true';
      const cancelledJobs: string[] = [];
      if (target.missing) {
        const wouldCancel: string[] = [];
        if (id === fx.WS_ID && state.history.activeJobs.length > 0) {
          wouldCancel.push(...state.history.activeJobs);
        }
        for (const o of orphans) {
          if (o.workspace_id === id && !o.decision && !wouldCancel.includes(o.job_id)) {
            wouldCancel.push(o.job_id);
          }
        }
        wouldCancel.sort();
        if (wouldCancel.length > 0 && !cancelJobs) {
          return error(
            409,
            'workspace.remove_would_cancel_jobs',
            `This project's folder cannot be reached now, so removing it would cancel its unfinished jobs (${wouldCancel.join(', ')}); nothing was removed.`,
            { jobs: wouldCancel, ids: wouldCancel.join(', ') },
          );
        }
        if (id === fx.WS_ID && state.history.activeJobs.length > 0) {
          state.history.activeJobs = [];
        }
        for (const o of orphans) {
          if (o.workspace_id === id && !o.decision) o.decision = 'abandon';
        }
        cancelledJobs.push(...wouldCancel);
      } else if (id === fx.WS_ID && state.history.activeJobs.length > 0) {
        return error(409, 'workspace.remove_jobs_active', 'Stop or finish the running jobs first.', {
          jobs: [...state.history.activeJobs],
          ids: state.history.activeJobs.join(', '),
        });
      }
      state.workspaces.splice(idx, 1);
      for (const s of Array.from(sources)) {
        if (s.url.includes(`/workspaces/${encodeURIComponent(id)}/events`)) {
          s.readyState = 2;
          s.onerror?.(new Event('error'));
        }
      }
      const homeCache = target.cache_location === 'home' ? `~/.orange/workspaces/${target.id}` : null;
      return json({
        id: target.id,
        name: target.name,
        path: target.path,
        missing: Boolean(target.missing),
        home_cache: homeCache,
        cancelled_jobs: cancelledJobs,
      });
    }
    if (path === '/config' && method === 'GET') return json(state.appConfig);
    if (path === '/config' && method === 'PATCH') {
      const rules = (body as { permissions?: { rules?: PermissionRule[] } })?.permissions?.rules ?? [];
      const unknown = rules.find((r) => !KNOWN_TOOL_TARGETS.has(r.tool));
      if (unknown) return error(422, 'permissions.unknown_tool', `unknown tool ${unknown.tool}`, { tool: unknown.tool });
      state.appConfig = deepMerge(state.appConfig as never, body as Record<string, unknown>) as never;
      return json(state.appConfig);
    }
    if (path === '/updates' && method === 'GET') return json(updatesInfo());
    if (path === '/updates/check' && method === 'POST') {
      if (!state.updates.canCheck) return error(409, 'updates.offline', 'demo mode never touches the network');
      if (state.updates.feed.length === 0) {
        const feed = 'https://api.github.com/repos/example/orange/releases?per_page=30';
        state.updates.error = { code: 'updates.feed_not_found', message: `${feed} answered 404`, at: now() };
        return error(502, 'updates.feed_not_found', `${feed} answered 404`, { feed, status: 404 });
      }
      const channel = updateSettings().channel;
      const latest = state.updates.feed.find((r) => channel === 'beta' || !r.prerelease) ?? null;
      state.updates.checked = { channel, at: now(), latest };
      state.updates.error = null;
      return json(updatesInfo());
    }
    if (path === '/privacy/dataflow' && method === 'GET') return json(dataflowReport(state, query.get('workspace')));
    if (path === '/permissions' && method === 'GET') return json(permissionsReport(state, query.get('workspace')));
    if (path === '/crash-reports' && method === 'GET') {
      return json({ items: state.crashReports, enabled: state.appConfig.telemetry?.crash_reports === true, directory: '~/.orange/crash-reports' });
    }
    if (path === '/crash-reports' && method === 'DELETE') {
      const removed = state.crashReports.length;
      state.crashReports = [];
      return json({ removed });
    }
    if ((m = path.match(/^\/crash-reports\/([^/]+)$/)) && method === 'GET') {
      const r = state.crashReports.find((x) => x.id === decodeURIComponent(m![1]!));
      return r ? json(r) : error(404, 'privacy.crash_report_not_found', 'There is no such crash report.');
    }
    if ((m = path.match(/^\/providers\/([^/]+)\/zero_data_retention$/)) && method === 'PUT') {
      const p = state.providers.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'models.provider_not_found', 'There is no such provider.', { provider: decodeURIComponent(m[1]!) });
      p.zero_data_retention = Boolean((body as { zero_data_retention?: boolean }).zero_data_retention);
      p.zdr = p.zero_data_retention || p.locality === 'this_machine' || p.locality === 'own_server';
      return json(p);
    }
    if (path === '/models' && method === 'GET') {
      const onlyProvider = query.get('provider');
      const liveIds = new Set(state.providers.map((p) => p.id));
      const out: ModelInfo[] = state.models.filter(
        (m) => (m.provider === 'local' || liveIds.has(m.provider)) && (!onlyProvider || m.provider === onlyProvider),
      );
      const seen = new Set(out.map((m) => m.id));
      for (const p of state.providers) {
        if (onlyProvider && p.id !== onlyProvider) continue;
        if (!p.configured) continue;
        const cache = p.preset ? undefined : state.providerModels[p.id];
        const cached = cache && cache.base_url === (p.base_url ?? null) ? cache.ids : [];
        for (const mid of [...cached, ...Object.keys(p.model_prices ?? {})]) {
          const refId = `${p.id}:${mid}`;
          if (seen.has(refId)) continue;
          seen.add(refId);
          const pr = providerModelPrice(p, mid);
          const meta = MOCK_REF_PRICES[mid];
          out.push({
            id: refId,
            provider: p.id,
            model: mid,
            name: mid,
            family: meta?.family ?? null,
            protocol: p.kind === 'anthropic-compatible' ? 'anthropic-messages' : 'openai-chat',
            cost:
              pr.input !== null && pr.output !== null
                ? { input: pr.input, output: pr.output, cache_read: pr.cache_read, cache_write: pr.cache_write }
                : null,
            price_source: pr.source,
            type: meta?.type ?? inferModelType(mid),
          });
        }
      }
      return json({ items: out, total: out.length });
    }
    if (path === '/models/routing' && method === 'GET') return json(routingView());
    if (path === '/models/routing' && method === 'PUT') {
      const b = body as {
        scope: 'app' | 'project';
        roles: Record<string, string | null>;
        fallbacks?: Record<string, string[] | null>;
        panels?: Record<string, string[] | null>;
      };
      for (const [role, model] of Object.entries(b.roles)) {
        const r = state.routing.roles.find((x) => x.role === role);
        if (!r) continue;
        if (r.panel != null && model) return error(422, 'models.panel_role', `${role} is a panel; it has no single model`, { role });
        r[b.scope] = model;
        r.model = r.project ?? r.app ?? null;
        r.source = r.project ? 'project' : r.app ? 'app' : 'unset';
      }
      for (const [role, refs] of Object.entries(b.fallbacks ?? {})) {
        const r = state.routing.roles.find((x) => x.role === role);
        if (!r) continue;
        if (r.panel != null && refs && refs.length) return error(422, 'models.panel_role', `${role} is a panel; it has no fallbacks`, { role });
        r.fallbacks_at = r.fallbacks_at ?? { app: null, project: null };
        r.fallbacks_at[b.scope] = refs && refs.length ? refs : null;
        const stored = r.fallbacks_at.project ?? r.fallbacks_at.app ?? [];
        r.fallbacks = stored.filter((m) => m !== r.model); // the resolver drops the one equal to the primary
        r.fallback_source = r.fallbacks_at.project ? 'project' : r.fallbacks_at.app ? 'app' : 'unset';
      }
      const applyPanel = (r: RoleRouting) => {
        const effective = r.panel?.project ?? r.panel?.app ?? [];
        r.from_panel = effective.length > 0;
        r.model = effective[0] ?? null;
        r.fallbacks = effective.slice(1);
        r.source = r.panel?.project ? 'project' : r.panel?.app ? 'app' : 'unset';
        r.fallback_source = r.source;
      };
      for (const [name, refs] of Object.entries(b.panels ?? {})) {
        const r = state.routing.roles.find((x) => x.role === name);
        if (!refs || refs.length === 0) {
          // clearing stays allowed for any name (remove old entries)
          if (r) {
            r.panel = r.panel ?? { app: null, project: null };
            r.panel[b.scope] = null;
            applyPanel(r);
          }
          continue;
        }
        if (!KNOWN_ROLES.has(name)) return error(422, 'models.role_unknown', `unknown role ${name}`, { role: name, known: [...KNOWN_ROLES] });
        if (!PANEL_ROLES.has(name)) return error(422, 'models.not_panel', `${name} is not a panel role`, { role: name });
        const members = [...new Set(refs.map((x) => x.trim()).filter((x) => x.length > 0))];
        const familyOf = (m: string) => state.models.find((x) => x.id === m)?.family ?? MOCK_REF_PRICES[m.split(':').slice(1).join(':')]?.family;
        const families = new Set(members.map(familyOf).filter((f): f is string => Boolean(f)));
        const minSize = PANEL_MIN_SIZE[name] ?? 3;
        if (members.length < minSize) {
          return error(422, 'models.panel_too_small', `panel ${name} has ${members.length} distinct models`, { panel: name, size: members.length, min_size: minSize, members });
        }
        if (families.size < PANEL_MIN_FAMILIES) {
          return error(422, 'models.panel_single_family', `panel ${name} uses ${families.size} known families`, { panel: name, families: [...families].sort(), family_count: families.size, min_families: PANEL_MIN_FAMILIES, unknown: members.filter((m) => !familyOf(m)) });
        }
        if (!r) continue;
        r.panel = r.panel ?? { app: null, project: null };
        r.panel[b.scope] = members;
        applyPanel(r);
      }
      emit('config.changed', null, { changed: ['models.roles'], source: 'api' });
      return json(routingView());
    }
    if (path === '/providers' && method === 'GET') return json({ items: state.providers });
    if (path === '/providers' && method === 'POST') {
      const b = body as {
        id: string;
        label?: string;
        kind: ProviderKind;
        base_url?: string;
        region?: 'cn' | 'intl' | null;
        api_key?: string;
        preset?: string;
        self_hosted?: boolean;
        price_multiplier?: number | null;
        model_prices?: Record<string, ModelPrice> | null;
      };
      if (b.id === 'local') {
        // reserved for Orange's own local models (optional components), as on the server
        return error(422, 'models.reserved_provider_id', 'provider id local is reserved', { provider: b.id, reason: 'reserved' });
      }
      if (!/^[a-z0-9][a-z0-9_-]{0,63}$/.test(b.id)) {
        return error(422, 'models.invalid_provider_id', `provider id ${b.id} is invalid`, { provider: b.id });
      }
      if (state.providers.some((p) => p.id === b.id)) {
        return error(409, 'models.provider_exists', `provider ${b.id} already exists`, { provider: b.id });
      }
      const normalizedUrl = b.base_url ? normalizeMockUrl(b.base_url, b.kind) : null;
      if (b.base_url && !normalizedUrl) {
        return error(422, 'models.invalid_base_url', 'Use an HTTPS API URL without credentials, query or fragment.');
      }
      // The key itself is deliberately not stored anywhere in the mock either.
      const loopback = normalizedUrl ? ['localhost', '127.0.0.1', '[::1]'].includes(new URL(normalizedUrl).hostname) : false;
      const thisMachine = b.kind === 'local' && (!normalizedUrl || loopback);
      const p: ProviderInfo = {
        id: b.id,
        label: b.label || b.id,
        kind: b.kind,
        base_url: normalizedUrl,
        preset: b.preset ?? null,
        configured: true,
        key_present: Boolean(b.api_key),
        enabled: true,
        region: b.region ?? null,
        custom: !b.preset && !thisMachine,
        price_multiplier: b.price_multiplier ?? null,
        model_prices: b.model_prices ? { ...b.model_prices } : {},
        locality: thisMachine ? 'this_machine' : 'remote',
        local: thisMachine,
        // the server's rule, simplified: an own address that is not this computer (and not Gemini)
        can_self_host: Boolean(normalizedUrl) && b.kind !== 'gemini' && !thisMachine,
      };
      state.providers.push(p);
      return json(p, 201);
    }
    if ((m = path.match(/^\/providers\/([^/]+)$/)) && method === 'PATCH') {
      const pid = decodeURIComponent(m[1]!);
      const p = state.providers.find((x) => x.id === pid);
      if (!p) return error(404, 'models.provider_not_found', 'There is no such provider.', { provider: pid });
      const b = (body ?? {}) as EditProviderRequest;
      if ('label' in b) p.label = b.label?.trim() || p.id;
      if ('kind' in b && b.kind) p.kind = b.kind;
      if ('region' in b) p.region = b.region ?? null;
      if ('base_url' in b) {
        const oldHost = mockHost(p.base_url);
        const nextUrl = b.base_url ? normalizeMockUrl(b.base_url, p.kind) : null;
        if (b.base_url && !nextUrl) {
          return error(422, 'models.invalid_base_url', 'Use an HTTPS API URL without credentials, query or fragment.');
        }
        p.base_url = nextUrl;
        const newHost = mockHost(p.base_url);
        if (oldHost !== newHost && p.self_hosted) {
          p.self_hosted_issue = 'stale';
          p.locality = 'remote';
          p.local = false;
          p.server_host = null;
        }
        if (state.providerTestResults[pid]?.suggested_base_url && state.providerTestResults[pid]?.suggested_base_url === p.base_url) {
          delete state.providerTestResults[pid];
        }
      }
      if ('price_multiplier' in b) p.price_multiplier = b.price_multiplier ?? null;
      if ('model_prices' in b) {
        if (!b.model_prices) {
          p.model_prices = {};
        } else {
          const prevMap = p.model_prices ?? {};
          const nextMap: Record<string, ModelPrice> = {};
          for (const [mid, raw] of Object.entries(b.model_prices)) {
            const prev = prevMap[mid];
            const merged: ModelPrice = {
              ...raw,
              currency: raw.currency ?? prev?.currency ?? 'USD',
            };
            if (!('cache_read' in raw) && prev?.cache_read != null) {
              merged.cache_read = prev.cache_read;
            }
            if (!('cache_write' in raw) && prev?.cache_write != null) {
              merged.cache_write = prev.cache_write;
            }
            if (merged.cache_read != null && merged.cache_read > merged.input) {
              return error(422, 'validation_failed', 'cache_read price cannot exceed the input price');
            }
            nextMap[mid] = merged;
          }
          p.model_prices = nextMap;
        }
      }
      return json(p);
    }
    if ((m = path.match(/^\/providers\/([^/]+)$/)) && method === 'DELETE') {
      const pid = decodeURIComponent(m[1]!);
      const idx = state.providers.findIndex((x) => x.id === pid);
      if (idx < 0) return error(404, 'models.provider_not_found', 'There is no such provider.', { provider: pid });
      state.providers.splice(idx, 1);
      delete state.providerModels[pid];
      delete state.providerTestResults[pid];
      return new Response(null, { status: 204 });
    }
    if ((m = path.match(/^\/providers\/([^/]+)\/usage$/)) && method === 'GET') {
      const pid = decodeURIComponent(m[1]!);
      const p = state.providers.find((x) => x.id === pid);
      if (!p || !p.configured) return error(404, 'models.provider_not_found', 'There is no such provider.', { provider: pid });
      const wsParam = query.get('workspace');
      const prefix = `${pid}:`;
      const appRoles: string[] = [];
      const projectRoles: string[] = [];
      for (const r of state.routing.roles) {
        const usesApp =
          Boolean(r.app?.startsWith(prefix)) ||
          Boolean(r.panel?.app?.some((ref) => ref.startsWith(prefix))) ||
          Boolean(r.fallbacks_at?.app?.some((ref) => ref.startsWith(prefix)));
        if (usesApp) appRoles.push(r.role);
        if (wsParam) {
          const usesProject =
            Boolean(r.project?.startsWith(prefix)) ||
            Boolean(r.panel?.project?.some((ref) => ref.startsWith(prefix))) ||
            Boolean(r.fallbacks_at?.project?.some((ref) => ref.startsWith(prefix)));
          if (usesProject) projectRoles.push(r.role);
        }
      }
      return json({ app: appRoles, project: projectRoles });
    }
    if ((m = path.match(/^\/providers\/([^/]+)\/models$/)) && method === 'GET') {
      const pid = decodeURIComponent(m[1]!);
      const p = state.providers.find((x) => x.id === pid);
      if (!p || !p.configured) return error(404, 'models.provider_not_found', 'There is no such provider.', { provider: pid });
      const refresh = query.get('refresh') === 'true';
      if (refresh) {
        const override = state.providerTestResults[pid];
        if (override && !override.ok) {
          return error(502, override.code ?? 'connection.http_error', override.message ?? 'Probe failed.', override as unknown as Record<string, unknown>);
        }
        if (!p.key_present && p.kind !== 'local') {
          const details = { ok: false, code: 'models.key_missing', message: 'No API key configured.', latency_ms: null, provider: pid };
          return error(502, 'models.key_missing', 'No API key configured.', details);
        }
        const ids = discoverIds(p);
        state.providerModels[pid] = { base_url: p.base_url ?? null, fetched_at: now(), ids };
      }
      const cache = state.providerModels[pid];
      const modelPrices = Object.fromEntries(
        Object.entries(p.model_prices ?? {}).map(([k, v]) => [k, { ...v }]),
      );
      if (!cache || cache.base_url !== (p.base_url ?? null)) {
        return json({ items: [], fetched_at: null, stale: true, model_prices: modelPrices });
      }
      return json({
        items: cache.ids.map((mid) => {
          const meta = MOCK_REF_PRICES[mid];
          return {
            id: `${pid}:${mid}`,
            model: mid,
            family: meta?.family ?? null,
            type: meta?.type ?? inferModelType(mid),
            price: providerModelPrice(p, mid),
          };
        }),
        fetched_at: cache.fetched_at,
        stale: false,
        model_prices: modelPrices,
      });
    }
    if ((m = path.match(/^\/providers\/([^/]+)\/key$/)) && method === 'PUT') {
      // Set / replace a key (also for built-in presets). The key itself is not stored by the mock.
      const p = state.providers.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'models.provider_not_found', 'There is no such provider.', { provider: decodeURIComponent(m[1]!) });
      if (!(body as { api_key?: string })?.api_key) return error(422, 'validation_failed', 'api_key is required.');
      p.key_present = true;
      return json(p);
    }
    if ((m = path.match(/^\/providers\/([^/]+)\/test$/)) && method === 'POST') {
      const pid = decodeURIComponent(m![1]!);
      const p = state.providers.find((x) => x.id === pid);
      if (!p) return error(404, 'not_found', 'Unknown provider.');
      const reqModel = (body as { model?: string } | undefined)?.model;
      if (reqModel) {
        const override = state.providerModelTestResults[`${pid}:${reqModel}`];
        if (override) return json(override);
        if (!p.key_present && p.kind !== 'local') {
          return json({ provider: pid, ok: false, code: 'models.key_missing', message: 'No API key configured.', latency_ms: null, cost_usd: null });
        }
        return json({ provider: pid, ok: true, code: null, message: null, latency_ms: 210, cost_usd: 0.00225 });
      }
      const override = state.providerTestResults[pid];
      if (override) return json(override);
      if (!p.key_present && p.kind !== 'local') {
        return json({ provider: pid, ok: false, message: 'No API key configured.', code: 'secrets.not_found', latency_ms: null });
      }
      const ids = discoverIds(p);
      if (p.configured) {
        state.providerModels[pid] = { base_url: p.base_url ?? null, fetched_at: now(), ids };
      }
      return json({ provider: pid, ok: true, status: 200, model_count: ids.length, code: null, message: null, latency_ms: 120 });
    }
    if (path === '/apis' && method === 'GET') return json({ items: state.apis });
    if (path === '/apis' && method === 'POST') {
      const b = body as { id: string; kind: string; api_key?: string; mailto?: string; enabled?: boolean };
      const existing = state.apis.find((a) => a.id === b.id);
      const enabled = b.enabled ?? (existing?.configured ? existing.enabled : !existing?.opt_in);
      const status = existing?.rate_limit;
      const next = {
        ...(existing ?? { id: b.id, kind: b.kind, enabled: true, key_present: false }),
        configured: true,
        enabled,
        mailto: b.mailto ?? existing?.mailto ?? null,
        mailto_effective: b.mailto ?? existing?.mailto_effective ?? existing?.mailto ?? null,
        key_present: Boolean(b.api_key) || Boolean(existing?.key_present),
        rate_limit: status ? { ...status, state: enabled ? (status.state === 'off' ? ('idle' as const) : status.state) : ('off' as const) } : status,
      };
      state.apis = [...state.apis.filter((a) => a.id !== b.id), next];
      return json(next);
    }
    if ((m = path.match(/^\/apis\/([^/]+)\/test$/)) && method === 'POST') return json({ ok: true, latency_ms: 180 });
    if ((m = path.match(/^\/providers\/([^/]+)\/self_hosted$/)) && method === 'PUT') {
      const p = state.providers.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'models.provider_not_found', 'There is no such provider.', { provider: decodeURIComponent(m[1]!) });
      const on = Boolean((body as { self_hosted?: boolean }).self_hosted);
      const host = p.base_url ? new URL(p.base_url).hostname : null;
      if (on && !p.can_self_host) {
        return error(422, 'models.self_hosted_invalid', 'cannot be marked as your own server', { provider: p.id, reason: 'vendor_host', host });
      }
      Object.assign(p, { self_hosted: on, self_hosted_issue: null, locality: on ? 'own_server' : 'remote', server_host: on ? host : null, local: on });
      return json(p);
    }

    // -- compute servers (no password / key fields; execution is planned) -------------------------
    if (path === '/compute/backends' && method === 'GET') {
      return json({ items: state.compute, kinds: [{ kind: 'local', builtin: true, available: true }, { kind: 'ssh', builtin: true, available: true }] });
    }
    if ((m = path.match(/^\/compute\/backends\/([^/]+)$/)) && method === 'PUT') {
      const id = decodeURIComponent(m[1]!);
      const b = body as Record<string, unknown> & { replace?: boolean };
      if (id === 'local') return error(422, 'compute.builtin_backend', '“local” is built in.', { backend: id });
      if (!b.host) return error(422, 'compute.invalid_backend', 'an ssh backend needs a host', { backend: id, field: 'host' });
      if (state.compute.some((x) => x.id === id) && b.replace === false) {
        return error(409, 'compute.backend_exists', `a compute server named ${id} already exists`, { backend: id });
      }
      const next = {
        id,
        kind: 'ssh',
        label: (b.label as string) ?? null,
        host: b.host as string,
        user: (b.user as string) ?? null,
        port: (b.port as number) ?? null,
        identity_file: (b.identity_file as string) ?? null,
        jump_host: (b.jump_host as string) ?? null,
        remote_workdir: (b.remote_workdir as string) ?? null,
        builtin: false,
        configured: true,
        execution: 'planned' as const,
        is_default: false,
      };
      state.compute = [...state.compute.filter((x) => x.id !== id), next];
      return json(next);
    }
    if ((m = path.match(/^\/compute\/backends\/([^/]+)$/)) && method === 'DELETE') {
      const id = decodeURIComponent(m[1]!);
      if (id === 'local') return error(422, 'compute.builtin_backend', '“local” is built in.', { backend: id });
      state.compute = state.compute.filter((x) => x.id !== id);
      return new Response(null, { status: 204 });
    }
    if ((m = path.match(/^\/compute\/backends\/([^/]+)\/test$/)) && method === 'POST') {
      const id = decodeURIComponent(m[1]!);
      const b = state.compute.find((x) => x.id === id);
      if (!b) return error(404, 'compute.backend_not_found', 'There is no such compute server.', { backend: id });
      if (b.builtin) {
        return json({ backend_id: id, kind: 'local', ok: true, reachable: true, latency_ms: 3, os: 'Darwin', arch: 'arm64', python: '3.12.7', cpus: 12, memory_gb: 36, gpus: [{ name: 'Apple M3 Pro GPU', vendor: 'apple', memory_mb: null }], warnings: [], details: {} });
      }
      if (b.host?.startsWith('new-')) {
        const target = b.user ? `${b.user}@${b.host}` : b.host;
        return json({ backend_id: id, kind: 'ssh', ok: false, reachable: false, code: 'compute.ssh_host_key_unknown', details: { backend: id, host: b.host, target, ssh_command: `ssh ${target}` } });
      }
      return json({ backend_id: id, kind: 'ssh', ok: true, reachable: true, latency_ms: 85, os: 'Linux', arch: 'x86_64', python: '3.11.9', cpus: 64, memory_gb: 503.5, gpus: [{ name: 'NVIDIA A100-SXM4-80GB', vendor: 'nvidia', memory_mb: 81920 }, { name: 'NVIDIA A100-SXM4-80GB', vendor: 'nvidia', memory_mb: 81920 }], warnings: [], details: {} });
    }

    const profiles = venueProfilesRoute(state.ownProfiles, state.venues, path, method, query, body);
    if (profiles) return profiles;

    // ranking lists (app-level, ~/.orange/venues/imports)
    if (path === '/venues/imports' && method === 'GET')
      return json({ items: state.rankLists, downloads: DOWNLOAD_HOSTS, official_pages: { ccf: CCF_LANDING_URL } });
    if (path === '/venues/imports' && method === 'POST') {
      const b = body as ImportRankListRequest;
      if (!b?.content_base64 === !b?.path) return error(422, 'validation_failed', 'give exactly one of path and content_base64');
      const text = b.content_base64 ? decodeBase64(b.content_base64) : '';
      const lines = text.split(/\r?\n/).filter((l) => l.trim());
      const header = (lines[0] ?? '').toLowerCase().split(',');
      if (!b.edition && !header.includes('edition'))
        return error(422, 'venues.import_failed', 'no edition column', { hint: 'edition' });
      if ((b.system === 'cssci' || b.system === 'cscd') && !b.tier && !header.includes('tier'))
        return error(422, 'venues.import_failed', 'no tier column', { hint_tier: 'tier' });
      const system = b.system ?? 'jcr';
      const edition = b.edition ?? 'unknown';
      const count = Math.max(lines.length - 1, 0);
      const key = `${system}-${edition.toLowerCase().replace(/[^a-z0-9]+/g, '-')}`;
      const label = LIST_LABELS[system] ?? system;
      const list: RankList = {
        key,
        system,
        label,
        edition,
        count,
        sources: [b.source ?? `csv:${b.filename ?? 'upload.csv'}`],
        licenses: b.license ? [b.license] : [],
        retrieved_at: now(),
        attributions: [],
        attribution_texts: [],
        unconfirmed: 0,
        custom: !(system in LIST_LABELS),
      };
      state.rankLists = [...state.rankLists.filter((l) => l.key !== key), list];
      const warnings =
        system === 'jcr'
          ? [{ code: 'jcr_year_warning', row: null, params: { system: 'jcr', edition }, message: 'JCR editions are often labelled by data year.' }]
          : [];
      if (b.workspace) emit('venue.imported', null, { system, edition, count, total: count, retrieved_at: now(), path: `venues/imports/${key}.jsonl` });
      return json({ results: [{ system, edition, count, total: count, replaced: 0, skipped: 0, warnings }], items: state.rankLists }, 201);
    }
    if ((m = path.match(/^\/venues\/imports\/([^/]+)$/)) && method === 'DELETE') {
      const key = decodeURIComponent(m[1]!);
      const list = state.rankLists.find((l) => l.key === key);
      if (!list) return error(404, 'venues.import_not_found', 'No imported ranking list with this key.', { key });
      state.rankLists = state.rankLists.filter((l) => l.key !== key);
      return json({ removed: list });
    }
    // the official CCF list from a PDF the user saved: the download's CCF answer, read on this machine
    const ccfFile = path === '/venues/imports/ccf' && method === 'POST';
    if (ccfFile) {
      const b = body as ImportCcfFileRequest;
      const text = b?.content_base64 ? decodeBase64(b.content_base64) : '';
      if (!text.startsWith('%PDF'))
        return error(422, 'venues.ccf_file_rejected', 'the CCF PDF was rejected (not_pdf)', { reason: 'not_pdf', url: CCF_LANDING_URL });
      state.ccfFileUploaded = true;
    }
    if (ccfFile || ((m = path.match(/^\/venues\/downloads\/(ccf|doaj)$/)) && method === 'POST')) {
      const which = (ccfFile ? 'ccf' : m?.[1]) as 'ccf' | 'doaj';
      const system = which;
      const edition = which === 'ccf' ? '2026' : '2026-12-04';
      const count = which === 'ccf' ? 3 : 2;
      // a refused download after a file upload keeps the stored official list (count 0, no rewrite)
      if (which === 'ccf' && state.ccfRefused && state.ccfFileUploaded && !ccfFile) {
        const warning = {
          code: 'ccf_official_kept',
          row: null,
          params: { cause: 'refused', reason: 'www.ccf.org.cn refused the automatic download (HTTP 403)', url: CCF_LANDING_URL, edition },
          message: 'The official CCF list could not be downloaded again.',
        };
        emit('venue.imported', null, { system, edition, count: 0, total: count, retrieved_at: now(), path: `venues/imports/${system}-${edition}.jsonl` });
        return json(
          {
            results: [{ system, edition, count: 0, total: count, replaced: 0, skipped: 0, warnings: [warning] }],
            items: state.rankLists,
            report: {
              edition,
              official: true,
              user_file: false,
              counts: { 'journal-A': 1, 'conference-A': 1, 'conference-B': 1 },
              matched: 2,
              official_only: 1,
              tier_conflicts: [],
              unconfirmed: ['Some Workshop'],
              official_error: 'www.ccf.org.cn refused the automatic download (HTTP 403)',
              hosts: [],
            },
          },
          201,
        );
      }
      const refused = which === 'ccf' && state.ccfRefused && !ccfFile;
      const attributions = which === 'ccf' ? ['ccf_official', 'ccfddl'] : ['doaj'];
      const attribution_texts =
        which === 'ccf'
          ? ['Data: official CCF list (ccf.org.cn), downloaded by you; not redistributed', 'Data: ccf-deadlines (ccfddl.com), MIT licence']
          : ['Data: DOAJ (doaj.org), CC BY-SA 4.0'];
      const attribution_text = which === 'doaj' ? attribution_texts[0] : undefined;
      const list: RankList = {
        key: `${system}-${edition}`,
        system,
        label: LIST_LABELS[system]!,
        edition,
        count,
        sources: [which === 'ccf' ? 'ccf-official:2026' : 'doaj:csv'],
        licenses: which === 'ccf' ? [] : ['CC BY-SA 4.0'],
        retrieved_at: now(),
        attributions,
        attribution_texts,
        unconfirmed: which === 'ccf' && !refused ? 1 : 0,
        custom: false,
      };
      state.rankLists = [...state.rankLists.filter((l) => l.key !== list.key), list];
      emit('venue.imported', null, { system, edition, count, total: count, retrieved_at: list.retrieved_at ?? now(), path: `venues/imports/${list.key}.jsonl` });
      const report =
        which === 'ccf'
          ? {
              edition,
              official: !refused,
              user_file: ccfFile,
              counts: refused ? {} : { 'journal-A': 1, 'conference-A': 1, 'conference-B': 1 },
              matched: refused ? 0 : 2,
              official_only: 1,
              tier_conflicts: [],
              unconfirmed: refused ? [] : ['Some Workshop'],
              official_error: refused ? 'www.ccf.org.cn refused the automatic download (HTTP 403)' : null,
              hosts: ccfFile ? [] : ['www.ccf.org.cn', 'api.openalex.org', 'ccfddl.com'],
            }
          : undefined;
      const warnings = refused
        ? [
            {
              code: 'ccf_official_unavailable',
              row: null,
              params: { cause: 'refused', reason: 'www.ccf.org.cn refused the automatic download (HTTP 403)', url: CCF_LANDING_URL },
              message: 'The official CCF list was NOT used.',
            },
          ]
        : ccfFile
          ? [
              {
                code: 'ccf_from_file',
                row: null,
                params: { edition, sha256: fakeSha('ccf-pdf'), pinned: 'no' },
                message: 'The official list was read from the PDF you provided.',
              },
            ]
          : [];
      return json(
        {
          results: [{ system, edition, count, total: count, replaced: 0, skipped: 0, warnings }],
          items: state.rankLists,
          report,
          attribution_text,
        },
        201,
      );
    }
    if (path === '/venues/ranks' && method === 'GET') {
      const q = (query.get('q') ?? '').toLowerCase();
      const items = state.venues.profiles.flatMap((p) => (p.name.toLowerCase().includes(q) ? (p.imported_ranks ?? []) : []));
      return json({ items, attributions: [] });
    }

    {
      const res = chatSkills.handleApp(method, path, query, body);
      if (res) return res;
    }
    if (!path.startsWith(ws)) {
      if (path.startsWith('/workspaces/')) {
        const idMatch = path.match(/^\/workspaces\/([^/]+)/);
        const target = idMatch ? state.workspaces.find((w) => w.id === decodeURIComponent(idMatch[1]!)) : undefined;
        if (target?.missing) {
          return error(404, 'workspace.not_found', 'Workspace folder is missing.', {
            workspace_id: target.id,
            path: target.path,
            missing: true,
          });
        }
        return error(404, 'workspace.not_found', 'No Orange workspace was found there.');
      }
      return error(404, 'not_found', `No mock route for ${method} ${path}`);
    }
    const primaryWs = state.workspaces.find((w) => w.id === fx.WS_ID);
    if (!primaryWs) {
      return error(404, 'workspace.not_found', 'No Orange workspace was found there.', { workspace_id: fx.WS_ID });
    }
    if (primaryWs.missing) {
      return error(404, 'workspace.not_found', 'Workspace folder is missing.', {
        workspace_id: primaryWs.id,
        path: primaryWs.path,
        missing: true,
      });
    }
    const sub = path.slice(ws.length);

    {
      const res = chatSkills.handle(method, sub, query, body);
      if (res) return res;
    }
    if (sub === '' && method === 'GET') return json(summary());
    if (sub === '/cache' && method === 'GET') {
      const w = state.workspaces[0]!;
      const loc: CacheLocationKind = w.cache_location ?? 'workspace';
      return json({
        location: loc,
        path: loc === 'home' ? `~/.orange/workspaces/${w.id}` : `${w.path}/.orange-cache`,
        size_bytes: 1_420_000,
        storage_warnings: w.storage_warnings ?? [],
      });
    }
    if (sub === '/cache/move' && method === 'POST') {
      const w = state.workspaces[0]!;
      if (w.read_only) return error(423, 'workspace.read_only', 'This workspace is read-only.');
      if (state.history.activeJobs.length > 0) {
        return error(409, 'workspace.jobs_active', 'Stop or finish the active jobs first.', {
          jobs: [...state.history.activeJobs],
          ids: state.history.activeJobs.join(', '),
        });
      }
      const b = body as { to?: CacheLocationKind };
      const to = b?.to;
      if (to !== 'home' && to !== 'workspace') {
        return error(422, 'validation_failed', 'to must be home or workspace', { field: 'to' });
      }
      const fromLoc: CacheLocationKind = w.cache_location ?? 'workspace';
      if (fromLoc === to) return error(409, 'cache.already_there', 'The cache is already there.');
      const fromPath = fromLoc === 'home' ? `~/.orange/workspaces/${w.id}` : `${w.path}/.orange-cache`;
      const toPath = to === 'home' ? `~/.orange/workspaces/${w.id}` : `${w.path}/.orange-cache`;
      w.cache_location = to;
      return json({
        workspace_id: w.id,
        from: fromPath,
        to: toPath,
        location: to,
        files: 18,
        bytes: 1_420_000,
        cache: { location: to, path: toPath },
      });
    }
    if (sub === '/history' && method === 'GET') {
      const limit = Math.max(1, Math.min(200, Number(query.get('limit') ?? 50) || 50));
      const skip = Math.max(0, Number(query.get('skip') ?? 0) || 0);
      if (state.history.status !== 'ok') {
        return json({
          status: state.history.status,
          items: [],
          has_more: false,
          hide_git: state.history.hide_git,
          auto_commit: state.history.auto_commit,
          last_rollback: state.history.last_rollback,
        });
      }
      const slice = state.history.items.slice(skip, skip + limit);
      return json({
        status: 'ok',
        items: slice,
        has_more: skip + limit < state.history.items.length,
        hide_git: state.history.hide_git,
        auto_commit: state.history.auto_commit,
        last_rollback: state.history.last_rollback,
      });
    }
    if ((m = sub.match(/^\/history\/([^/]+)$/)) && method === 'GET') {
      if (state.history.status === 'no_repo') return error(409, 'snapshots.no_repo', 'This workspace has no version history.');
      if (state.history.status === 'unavailable') return error(409, 'snapshots.git_unavailable', 'git is not installed.');
      const ver = decodeURIComponent(m[1]!);
      const entry = state.history.items.find((x) => x.commit === ver || x.short === ver || x.commit.startsWith(ver));
      if (!entry) return error(404, 'snapshots.not_found', 'There is no such version of this workspace.');
      const current = state.history.items[0]?.commit === entry.commit;
      const blockers = [...state.history.extraBlockers];
      if (state.history.activeJobs.length > 0) blockers.push('workspace.jobs_active');
      if (state.workspaces[0]!.read_only) blockers.push('workspace.read_only');
      const changed = current ? [] : state.history.changedFiles;
      const changedTotal = current ? 0 : (state.history.changedTotal ?? changed.length);
      return json({
        commit: entry.commit,
        short: entry.short,
        at: entry.at,
        subject: entry.subject,
        reasons: entry.reasons,
        current,
        to_seq: Math.max(1, seq - 10),
        schema_version: state.workspaces[0]!.schema_version ?? 1,
        changed_files: changed,
        changed_total: changedTotal,
        jobs_active: [...state.history.activeJobs],
        blockers,
        can_rollback: blockers.length === 0,
      });
    }
    if ((m = sub.match(/^\/history\/([^/]+)\/rollback$/)) && method === 'POST') {
      const w = state.workspaces[0]!;
      if (w.read_only) return error(423, 'workspace.read_only', 'This workspace is read-only.');
      if (state.history.status === 'no_repo') return error(409, 'snapshots.no_repo', 'This workspace has no version history.');
      if (state.history.status === 'unavailable') return error(409, 'snapshots.git_unavailable', 'git is not installed.');
      const b = body as { confirm?: boolean };
      if (b?.confirm !== true) return error(422, 'validation_failed', 'confirm the rollback', { field: 'confirm' });
      if (state.history.activeJobs.length > 0) {
        return error(409, 'workspace.jobs_active', 'Stop or finish the active jobs first.', {
          jobs: [...state.history.activeJobs],
          ids: state.history.activeJobs.join(', '),
        });
      }
      const ver = decodeURIComponent(m[1]!);
      const entry = state.history.items.find((x) => x.commit === ver || x.short === ver || x.commit.startsWith(ver));
      if (!entry) return error(404, 'snapshots.not_found', 'There is no such version of this workspace.');
      const ts = now();
      const n = state.history.items.length + 1;
      const beforeCommit = `b0f0${String(n).padStart(4, '0')}`.padEnd(40, 'a');
      const beforeShort = beforeCommit.slice(0, 7);
      const afterCommit = `af7e${String(n + 1).padStart(4, '0')}`.padEnd(40, 'b');
      const afterShort = afterCommit.slice(0, 7);
      const date = entry.at.slice(0, 10);
      const beforeEntry: SnapshotEntry = {
        commit: beforeCommit,
        short: beforeShort,
        at: ts,
        subject: `Orange snapshot: before rollback to ${entry.short}`,
        author_name: 'Orange',
        by_orange: true,
        reasons: [{ kind: 'before_rollback', subject: entry.short }],
      };
      const afterEntry: SnapshotEntry = {
        commit: afterCommit,
        short: afterShort,
        at: ts,
        subject: `Orange snapshot: rolled back to ${entry.short}${date ? ` (${date})` : ''}`,
        author_name: 'Orange',
        by_orange: true,
        reasons: [{ kind: 'rolled_back', subject: entry.short, ...(date ? { value: date } : {}) }],
      };
      state.history.items.unshift(beforeEntry);
      state.history.items.unshift(afterEntry);
      const toSeq = Math.max(1, seq - 10);
      state.history.last_rollback = { to_commit: entry.commit, to_seq: toSeq, before_commit: beforeCommit, ts };
      emit('workspace.rolled_back', w.id, { to_commit: entry.commit, to_seq: toSeq, before_commit: beforeCommit, effective: [[1, toSeq]] }, WEB_USER);
      const changed = state.history.changedFiles;
      const changedTotal = state.history.changedTotal ?? changed.length;
      return json({
        to_commit: entry.commit,
        short: entry.short,
        at: entry.at,
        to_seq: toSeq,
        before_commit: beforeCommit,
        before_short: beforeShort,
        after_commit: afterCommit,
        jobs_marked: [],
        changed_files: changed,
        changed_total: changedTotal,
        last_seq: seq,
      });
    }
    if (sub === '/config' && method === 'GET') return json(state.config);
    if (sub === '/config' && method === 'PATCH') {
      const permissionRules = (body as { permissions?: { rules?: PermissionRule[] } })?.permissions?.rules ?? [];
      const unknownTool = permissionRules.find((r) => !KNOWN_TOOL_TARGETS.has(r.tool));
      if (unknownTool) return error(422, 'permissions.unknown_tool', `unknown tool ${unknownTool.tool}`, { tool: unknownTool.tool });
      const systems = (body as { venues?: { systems?: unknown } })?.venues?.systems;
      if (Array.isArray(systems)) {
        // like the server: new ids must be known; ids already in the basis stay accepted
        const known = new Set([
          ...(state.venues.available_systems ?? []).filter((x) => !x.missing).map((x) => x.id),
          ...(state.config.venues?.systems ?? []).map(canonicalSystem),
        ]);
        const bad = systems.find((x) => typeof x !== 'string' || !known.has(canonicalSystem(x)));
        if (bad !== undefined) return error(422, 'venues.unknown_system', `unknown evaluation system ${String(bad)}`, { system: String(bad) });
        (body as { venues: { systems: string[] } }).venues.systems = [...new Set(systems.map((x) => canonicalSystem(String(x))))];
      }
      state.config = deepMerge(state.config as never, body as Record<string, unknown>) as never;
      if (state.config.budget) {
        state.budget = { ...state.budget, currency: state.config.budget.currency, limit: state.config.budget.project_limit };
      }
      emit('config.changed', null, { changed: Object.keys(body as object), source: 'api' });
      return json(state.config);
    }
    if (sub === '/judgement' && method === 'GET') return json(ratings.judgement());
    if (sub === '/judgement:withhold' && method === 'POST') {
      const { ids, withheld } = body as { ids: string[]; withheld: boolean };
      for (const p of state.points) {
        if (!ids.includes(p.id) || ratings.withheld(p) === withheld) continue;
        ratings.withhold(p, withheld);
        touch(p);
        emit('point.note_withheld', p.id, { withheld }, WEB_USER);
      }
      return json(ratings.judgement());
    }
    if (sub === '/judgement:claim' && method === 'POST') {
      if (state.imported) state.imported = { ...state.imported, mine: (body as { mine: boolean }).mine };
      return json(ratings.judgement());
    }
    if (sub === '/ratings/next' && method === 'GET') return json(ratings.next());
    if (sub === '/ratings:seen' && method === 'POST') {
      for (const id of (body as { ids: string[] }).ids) if (!state.ratings.seen.has(id)) state.ratings.seen.set(id, new Date().toISOString());
      return new Response(null, { status: 204 });
    }
    if (sub === '/ratings:skip' && method === 'POST') return json(ratings.skip(body as SkipRatingRequest));
    if ((m = sub.match(/^\/points\/([^/]+)\/rating$/)) && method === 'POST') {
      const p = state.points.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'point.not_found', 'Research point not found.');
      const result = ratings.rate(p, body as RateRequest);
      return typeof result === 'string' ? error(409, result, `research point ${p.id} cannot be rated (${result})`) : json(result);
    }
    if (sub === '/direction' && method === 'GET') return json(state.direction);
    if (sub === '/direction' && method === 'PUT') {
      const b = body as { text: string; revision: number };
      if (b.revision !== state.direction.revision) {
        return error(409, 'conflict', 'The direction was changed elsewhere.', { expected: b.revision, actual: state.direction.revision });
      }
      const changed = b.text !== state.direction.text;
      state.direction = { ...state.direction, text: b.text, revision: state.direction.revision + 1, updated_at: now() };
      emit('direction.set', null, { chars: b.text.length, text_sha256: fakeSha(b.text) });
      // Contract (g): a changed text starts an analyze job; the checklist arrives with direction.analyzed.
      if (changed) {
        pendingAnalyses.push(newJob('analyze', {}).id);
        if (options.simulate) setTimeout(finishAnalyses, 2500);
      }
      return json(state.direction);
    }
    if (sub === '/direction/scan' && method === 'POST') return json(newJob('scan', {}), 202);
    if (sub === '/direction/subdirections' && method === 'POST') {
      const b = body as { selected: string[]; revision: number };
      if (b.revision !== state.direction.revision) {
        return error(409, 'conflict', 'The direction was changed elsewhere.', { expected: b.revision, actual: state.direction.revision });
      }
      state.direction = {
        ...state.direction,
        subdirections: (state.direction.subdirections ?? []).map((x) => ({ ...x, selected: b.selected.includes(x.id) })),
        revision: state.direction.revision + 1,
        updated_at: now(),
      };
      emit('direction.subdirections_selected', null, { selected: b.selected, source: 'user' }, WEB_USER);
      return json(state.direction);
    }
    {
      const res = plans.handle(method, sub, query, body) ?? runs.handle(method, sub, query, body);
      if (res) return res;
    }
    {
      const res = results.handle(method, sub, body);
      if (res) return res;
    }
    if ((m = sub.match(/^\/chat\/([^/]+)\/attachments(?:\/([^/]+))?$/))) {
      const thread = decodeURIComponent(m[1]!);
      const name = m[2] !== undefined ? decodeURIComponent(m[2]) : undefined;
      const files = state.attachments.get(thread) ?? [];
      if (name === undefined && method === 'GET') {
        return json({ items: files, limits: { files: 20, file_bytes: 10 * 1024 * 1024, total_bytes: 50 * 1024 * 1024 } });
      }
      if (name === undefined && method === 'POST') {
        const b = body as { name?: string; content_base64?: string; overwrite?: boolean };
        const fileName = (b.name ?? '').split(/[\\/]/).pop() ?? '';
        const suffix = fileName.toLowerCase().match(/\.(md|markdown|txt|pdf)$/)?.[1];
        if (!suffix || !b.content_base64) {
          return error(422, 'kb.session_attachment_rejected', 'only .md, .markdown, .txt and .pdf files can be attached', { reason: 'unsupported', name: fileName });
        }
        const size = Math.floor((b.content_base64.length * 3) / 4);
        if (files.some((f) => f.name === fileName) && !b.overwrite) {
          return error(422, 'kb.session_attachment_rejected', `another file named ${fileName} is already attached`, { reason: 'exists', name: fileName });
        }
        const info = { name: fileName, size, media_type: (suffix === 'markdown' ? 'md' : suffix) as 'md' | 'txt' | 'pdf' };
        state.attachments.set(thread, [...files.filter((f) => f.name !== fileName), info].sort((a, c) => a.name.localeCompare(c.name)));
        return json({ ...info, indexing: true }, 201);
      }
      if (name !== undefined && method === 'DELETE') {
        if (!files.some((f) => f.name === name)) return error(404, 'not_found', 'no such attachment', { name });
        state.attachments.set(thread, files.filter((f) => f.name !== name));
        return new Response(null, { status: 204 });
      }
      if (name === undefined && method === 'DELETE') {
        state.attachments.delete(thread);
        return new Response(null, { status: 204 });
      }
    }
    if (sub === '/venues' && method === 'GET') {
      const systems = [...new Set((state.config.venues?.systems ?? []).map(canonicalSystem))];
      const listed = (state.venues.available_systems ?? []).filter((x) => !x.missing);
      const missing = systems
        .filter((id) => !listed.some((x) => x.id === id))
        .map((id) => ({ id, label: id, kind: null, tiers: [], data: 'user_import', imported: 0, custom: true, missing: true }));
      return json({ ...state.venues, systems, available_systems: [...listed, ...missing] });
    }
    if (sub === '/budget' && method === 'GET') return json(state.budget);
    if (sub === '/budget/report' && method === 'GET') return json(state.budgetReport);
    if (sub === '/budget/raise' && method === 'POST') {
      const b = body as { amount: number; currency?: 'CNY' | 'USD'; scope: 'project' | 'job' | 'point'; scope_id?: string };
      if (b.scope === 'project') {
        if (state.budget.limit == null) return error(409, 'budget.no_limit', 'the project budget has no limit', { scope: 'project', scope_id: '' });
        state.budget = { ...state.budget, limit: state.budget.limit + b.amount };
        return json(state.budget);
      }
      if (b.scope === 'job') {
        const j = state.jobs.find((x) => x.id === b.scope_id);
        if (!j) return error(404, 'job.not_found', 'Job not found.');
        if (['completed', 'failed', 'cancelled'].includes(j.state)) return error(409, 'budget.job_finished', `job ${j.id} has ended`, { job_id: j.id, state: j.state });
        if (!j.progress || j.progress.budget == null) return error(409, 'budget.no_limit', 'the job budget has no limit', { scope: 'job', scope_id: j.id });
        const newBudget = j.progress.budget + b.amount;
        const spent = j.progress.spent;
        j.progress = { ...j.progress, budget: newBudget };
        const cur = j.progress.currency ?? state.budget.currency;
        return json({
          ...state.budget,
          scope_status: { scope: 'job', scope_id: j.id, currency: cur, limit: newBudget, spent, remaining: newBudget - spent, exhausted: spent >= newBudget },
        });
      }
      const p = state.points.find((x) => x.id === b.scope_id);
      const resumed: string[] = [];
      if (p && p.flags.paused && p.flags.paused_reason === 'budget') {
        p.flags = { ...p.flags, paused: false, paused_reason: null };
        p.revision += 1;
        resumed.push(p.id);
        emit('point.flagged', p.id, { flag: 'paused', value: false }, WEB_USER);
      }
      return json({ ...state.budget, resumed_points: resumed });
    }
    if (sub.startsWith('/references')) {
      const res = handleReferences(method, sub, query, body);
      if (res) return res;
    }
    if (sub === '/papers:templates' && method === 'GET') {
      const venue = query.get('venue');
      const items = state.templates.map((x) => ({
        ...x,
        papers: state.papers.filter((p) => p.detail.template === x.id).map((p) => p.detail.id),
        ...(venue ? { official: x.venues.includes(venue) && x.languages.includes(query.get('language') ?? 'en') } : {}),
      }));
      return json({ items: items.sort((a, b) => Number('official' in b && b.official) - Number('official' in a && a.official)) });
    }
    if (sub === '/papers:templates' && method === 'POST') {
      const b = body as AddPaperTemplateRequest;
      if (state.templateSamples.length > 0 && !b.sample) {
        return error(409, 'papers.template_choose_sample', 'several sample papers', { candidates: state.templateSamples });
      }
      const name = b.title || b.name.replace(/\.zip$/, '');
      const id = name.toLowerCase().replace(/[^a-z0-9]+/g, '-');
      const old = state.templates.find((x) => x.id === id);
      if (old && !b.replace) return error(409, 'papers.template_exists', 'there already', { template: id, name: old.name, layer: old.layer, papers: 'none' });
      const made: PaperTemplate = {
        id, name, layer: 'user', languages: ['en'], venues: [...new Set([...(old?.venues ?? []), ...(b.venue ? [b.venue] : [])])], imported: true, state: state.templateReport.trial.ok ? 'ready' : 'failed', short_title: false,
      }; // prettier-ignore
      state.templates = [...state.templates.filter((x) => x !== old), made];
      return json({ template: made, report: state.templateReport }, 201);
    }
    if (sub.startsWith('/papers:templates/')) {
      const found = state.templates.find((x) => x.id === decodeURIComponent(sub.split('/')[2]!) && (method === 'GET' || x.layer === 'user'));
      if (found && method === 'DELETE') {
        state.templates = state.templates.filter((x) => x !== found);
        return json({ papers: state.papers.filter((p) => p.detail.template === found.id).map((p) => p.detail.id) });
      }
      if (found && method === 'POST') found.state = state.templateReport.trial.ok ? 'ready' : 'failed';
      if (found && method !== 'PATCH') return json({ template: found, report: found.imported ? state.templateReport : null });
      if (!found) return error(404, 'papers.template_not_found', 'not one of your own templates', { template: sub.split('/')[2], layer: 'none' });
      found.venues = (body as { venues: string[] }).venues;
      return json(found);
    }
    if (sub.startsWith('/papers') && !sub.startsWith('/papers:')) {
      const res = handlePapers(method, sub, query, body);
      if (res) return res;
    }
    if (sub === '/papers:pack' && method === 'POST') {
      const b = body as { points: string[]; zip?: boolean };
      const unknown = b.points.find((id) => !state.points.some((p) => p.id === id));
      if (unknown) return error(404, 'point.not_found', `research point ${unknown} does not exist`, { point_id: unknown });
      const name = `writing-pack-${b.points.join('-')}-20261128-120000${b.zip ? '.zip' : ''}`;
      state.packs.push(name);
      const warnings = b.points
        .map((id) => state.points.find((p) => p.id === id)!)
        .flatMap((p) => {
          if (p.status === 'verified' && p.evidence_type === 'reasoning' && isCheckOutdated(p)) {
            return [{ code: 'point_changed_unchecked', point_id: p.id }];
          }
          if (['verified', 'selected', 'in_progress', 'completed'].includes(p.status)) return [];
          return [{ code: 'point_not_verified', point_id: p.id, detail: p.status }];
        });
      return json(
        {
          name,
          path: `/Users/demo/projects/neural-operators/papers/packs/${name}`,
          relative_path: `papers/packs/${name}`,
          zip: Boolean(b.zip),
          files: 12,
          bytes: 24576,
          in_workspace: true,
          download: b.zip ? `/api${ws}/papers/packs/${name}` : undefined,
          manifest: {
            format: 'orange-writing-pack',
            version: 1,
            points: b.points.map((id) => ({ id, revision: 1, verified: !warnings.some((w) => w.point_id === id) })),
            venue: { id: 'tier/ccf-a-ai-ml-conf', name: 'CCF-A AI/ML conferences' },
            references: { included: ['li2021fourier', 'lu2021learning'], excluded: [] },
            runs: { included: state.runs.filter((r) => b.points.includes(r.point_id ?? '') && r.mark !== 'void').map((r) => r.id), excluded: [] },
          },
          warnings,
        },
        201,
      );
    }

    if (sub === '/points' && method === 'GET') {
      const archived = query.get('archived') === 'true';
      const statuses = query.getAll('status');
      const origin = query.get('origin');
      return json({
        items: state.points
          .filter(
            (p) => (archived || p.status !== 'archived') && (statuses.length === 0 || statuses.includes(p.status)) && (!origin || p.origin === origin),
          )
          .map(summaryRow),
      });
    }
    if (sub === '/points:pdf' && method === 'POST') {
      // one PDF per request, like the server (≤ 10 MiB; stored under references/pdf/)
      const b = body as { name?: string; content_base64?: string };
      if (!b?.name || !b.content_base64) return error(422, 'points.pdf_rejected', 'The file is empty.', { reason: 'empty' });
      if (!b.name.toLowerCase().endsWith('.pdf')) return error(422, 'points.pdf_rejected', 'Not a PDF file.', { reason: 'not_pdf', name: b.name });
      if (b.content_base64.length > 14 * 1024 * 1024) return error(422, 'points.pdf_rejected', 'The file is too large.', { reason: 'too_large', name: b.name });
      const sha256 = b.content_base64.length.toString(16).padStart(64, '0');
      state.uploadedPdfs.add(sha256);
      return json({ name: b.name, path: `references/pdf/${sha256.slice(0, 12)}-${b.name}`, sha256, size: Math.floor((b.content_base64.length * 3) / 4) }, 201);
    }
    if (sub === '/points' && method === 'POST') {
      const b = body as {
        idea?: string;
        title?: string;
        hypothesis?: string;
        method?: string;
        datasets?: string[];
        papers?: string[];
        pdfs?: { name?: string; content_base64?: string; stored?: { path: string; sha256: string } }[];
        venue?: string;
        draft?: boolean;
      };
      const idea = (b.idea ?? '').trim();
      if (!idea) return error(422, 'validation_failed', 'the idea must not be empty', { fields: ['idea'] });
      if ((b.pdfs ?? []).length > 5) return error(422, 'points.pdf_rejected', 'At most 5 PDFs per point.', { reason: 'too_many' });
      if ((b.pdfs ?? []).some((f) => f.stored && !state.uploadedPdfs.has(f.stored.sha256)))
        return error(422, 'points.pdf_rejected', 'The stored PDF is missing.', { reason: 'not_a_file' });
      const pdfName = (f: { name?: string; stored?: { path: string } }) => f.name ?? f.stored?.path.split('/').pop() ?? 'paper.pdf';
      const pdfPath = (f: { name?: string; stored?: { path: string } }) => f.stored?.path ?? `references/pdf/000000000000-${pdfName(f)}`;
      if (b.venue && !fx.venues.targets.some((x) => x.id === b.venue) && !fx.venues.profiles.some((x) => x.id === b.venue))
        return error(422, 'venues.not_found', `No venue or tier profile "${b.venue}".`, { id: b.venue });
      const ts = now();
      const draft = b.draft === true;
      const job = draft ? newJob('draft', { point_ids: [] }) : null;
      const p: ResearchPoint = {
        ...clone(fx.points[2]!),
        id: nextId('P', state.points),
        slug: '',
        origin: 'user',
        status: draft ? 'draft' : 'unverified',
        title: (b.title ?? idea).split('\n')[0]!.slice(0, 120),
        problem: idea,
        hypothesis: b.hypothesis ?? null,
        method: b.method ?? null,
        flags: { needs_input: false, paused: false, failed: false, stale: false },
        conclusion: null,
        cost_usd: 0,
        primary_venue: b.venue ?? null,
        history: [{ from: null, to: draft ? 'draft' : 'unverified', action: 'create', actor: WEB_USER, reason: null, ts }],
        revision: 1,
        created_at: ts,
        updated_at: ts,
        // the mock drafts at once: the papers count as found, the PDFs as read
        draft: draft ? { job_id: job!.id, completed: true, error: null } : null,
        user_inputs: {
          idea,
          title: b.title ?? null,
          hypothesis: b.hypothesis ?? null,
          method: b.method ?? null,
          dataset: null,
          datasets: b.datasets ?? [],
          papers: b.papers ?? [],
          pdfs: (b.pdfs ?? []).map((f) => ({
            name: pdfName(f),
            path: pdfPath(f),
            sha256: f.stored?.sha256 ?? '0'.repeat(64),
            size: f.content_base64?.length ?? 1,
          })),
          references: [
            ...(b.papers ?? []).map((x) => ({
              input: x,
              kind: (/^10\./.test(x) ? 'doi' : /arxiv/i.test(x) ? 'arxiv' : 'title') as 'doi' | 'arxiv' | 'title',
              status: 'resolved' as const,
              work: { key: `doi:${x}`, title: `Paper ${x}`, verified: true, differences: {} },
              pdf_path: null,
              pdf_title: null,
              pages: null,
              hidden_text_removed: false,
              issues: [],
            })),
            ...(b.pdfs ?? []).map((f) => ({
              input: pdfName(f),
              kind: 'pdf' as const,
              status: 'read' as const,
              work: null,
              pdf_path: pdfPath(f),
              pdf_title: pdfName(f).replace(/\.pdf$/i, ''),
              pages: 1,
              hidden_text_removed: false,
              issues: [],
            })),
          ],
          venue: b.venue ?? null,
          source: null,
        },
      };
      state.points.push(p);
      if (job) {
        job.params = { point_ids: [p.id] };
        Object.assign(job, { state: 'completed' });
      }
      emit('point.created', p.id, { display_id: p.id, point: { origin: p.origin, status: p.status, title: p.title, slug: p.slug } }, WEB_USER);
      return json({ ...detail(p), ...(job ? { draft_job: job.id } : {}) }, 201);
    }
    if ((m = sub.match(/^\/points\/([^/]+)\/confirm$/)) && method === 'POST') {
      const p = state.points.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'point.not_found', 'Research point not found.');
      const b = (body ?? {}) as { revision?: number; patch?: Record<string, unknown> };
      if (b.revision !== undefined && b.revision !== p.revision)
        return error(409, 'conflict', `${p.id} was changed elsewhere (revision ${p.revision}, request had ${b.revision}).`, { expected: b.revision, actual: p.revision });
      if (p.status !== 'draft') return error(409, 'point.invalid_transition', `${p.id} is not a draft.`, { reason: 'not_allowed' });
      const refused = cardPatchErrors(b.patch ?? {});
      if (refused.length) return error(422, 'validation_failed', 'invalid point patch', { errors: refused });
      Object.assign(p, b.patch ?? {});
      const ts = now();
      p.history.push({ from: 'draft', to: 'unverified', action: 'confirm', actor: WEB_USER, reason: null, ts });
      Object.assign(p, { status: 'unverified', revision: p.revision + 1, updated_at: ts, flags: { ...p.flags, needs_input: false } });
      for (const q of state.questions) if (q.point_id === p.id && q.status === 'open') q.status = 'cancelled';
      emit('point.transitioned', p.id, { from: 'draft', to: 'unverified', action: 'confirm' }, WEB_USER);
      return json(detail(p));
    }
    if ((m = sub.match(/^\/points\/([^/]+)\/sync$/)) && method === 'POST') {
      const p = state.points.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'point.not_found', 'Research point not found.');
      return json({ result: { point_id: p.id, patch: {}, conflicts: [] }, point: detail(p) });
    }
    if ((m = sub.match(/^\/points\/([^/]+)$/)) && method === 'PATCH') {
      const p = state.points.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'point.not_found', 'Research point not found.');
      const b = body as { revision?: number; patch?: Record<string, unknown> };
      if (b?.revision !== p.revision)
        return error(409, 'conflict', `${p.id} was changed elsewhere (revision ${p.revision}, request had ${b?.revision}).`, { expected: b?.revision, actual: p.revision });
      const refused = cardPatchErrors(b.patch ?? {});
      if (refused.length) return error(422, 'validation_failed', 'invalid point patch', { errors: refused });
      const patch = b.patch ?? {};
      const normText = (v: unknown) => (typeof v === 'string' ? v.trim().replace(/\s+/g, ' ') : '');
      const claimChanged = (['hypothesis', 'method'] as const).some(
        (k) => k in patch && normText(p[k]) !== '' && normText(patch[k]) !== normText(p[k]),
      );
      Object.assign(p, patch, { revision: p.revision + 1, updated_at: now() });
      if (claimChanged && p.experiment_evidence) {
        p.experiment_evidence = { ...p.experiment_evidence, card_changed: true, valid: false };
        if (p.evidence_type === 'experiment') p.evidence_type = null;
        p.outdated_verdicts = p.venue_fit.map((f) => f.target_id);
      }
      emit('point.updated', p.id, { patch }, WEB_USER);
      return json(detail(p));
    }
    if (sub === '/points:import' && method === 'POST') {
      const b = body as { text?: string; content_base64?: string; name?: string; max_points?: number; venue?: string };
      if (!b?.text && !b?.content_base64) return error(422, 'points.import_rejected', 'Give a file or text.', { reason: 'no_source' });
      if (b.text && b.content_base64) return error(422, 'points.import_rejected', 'Give a file or text, not both.', { reason: 'two_sources' });
      return json(newJob('draft', { source: { name: b.name ?? 'notes.md' }, max_points: b.max_points ?? 10, venue: b.venue ?? null }), 202);
    }
    if ((m = sub.match(/^\/points\/([^/]+)$/)) && method === 'GET') {
      const p = state.points.find((x) => x.id === decodeURIComponent(m![1]!));
      return p ? json(detail(p)) : error(404, 'point.not_found', 'Research point not found.');
    }
    if ((m = sub.match(/^\/points\/([^/]+)\/evidence$/)) && method === 'POST') {
      // routes/points.py record_evidence, canned: E = 3 from the named runs; runs of another point are refused
      const p = state.points.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'point.not_found', 'Research point not found.');
      const b = body as EvidenceRequest & { dry_run?: boolean };
      if (!b.dry_run && state.workspaces[0]!.read_only) return error(423, 'workspace.read_only', 'This workspace is read-only.');
      const named = (['method', 'baseline', 'ablation'] as const).flatMap((arm) => (b[arm] ?? []).map((id) => ({ arm, id })));
      const refused = named.flatMap(({ id }) => {
        const run = state.runs.find((r) => r.id === id);
        return !run ? [{ run: id, reason: 'not_found' }] : run.point_id !== p.id ? [{ run: id, reason: 'other_point' }] : [];
      });
      if (refused.length > 0) return error(422, 'point.evidence_runs_refused', 'Some runs cannot be used.', { point_id: p.id, runs: refused });
      if (!b.dry_run && ((b.revision ?? p.revision) !== p.revision || (b.plan_seq ?? plans.seq(p.id)) !== plans.seq(p.id))) return error(409, 'conflict', `${p.id} was changed elsewhere.`);
      const arm = (name: 'method' | 'baseline', mean: number) => ({ seeds: (b[name] ?? []).map((_, i) => i + 1), n: b[name]?.length ?? 0, mean, std: 0.01 });
      const evidence: ExperimentEvidence = {
        metric: b.metric,
        split: b.split ?? null,
        better: b.better,
        runs: named.map(({ arm: a, id }) => ({ run_id: id, experiment_id: 'E0001', arm: a, used: true, reason: null })),
        values: [],
        method: arm('method', 0.91),
        baseline: arm('baseline', 0.81),
        difference: 0.1,
        paired: true,
        stable: true,
        p_value: 0.25,
        seeds: Math.min(b.method.length, b.baseline.length),
        e_score: 3,
        reason: 'stable',
        notes: ['too_few_seeds_for_test'],
        rule_version: 'experiment-evidence-1',
        rigor: b.rigor ?? {},
        rigor_notes: b.rigor_notes ?? {},
        void_runs: [],
        card_changed: false,
        plan: plans.evidence(p.id, b) ?? null,
      };
      const assessment = { targets: ['tier/ccf-b-ai-ml-conf'], planned: true, reason: null };
      const passes = RIGOR_ITEMS.every((item) => evidence.rigor[item] === true);
      if (b.dry_run) {
        return json({ dry_run: true, revision: p.revision, plan_seq: plans.seq(p.id), evidence, passes, status: { from: p.status, to: p.status }, conclusion: p.conclusion, assessment });
      }
      p.experiment_evidence = { ...evidence, recorded_by: WEB_USER, recorded_at: now(), valid: true, passes };
      p.evidence_type = 'experiment';
      p.outdated_verdicts = p.venue_fit.map((f) => f.target_id);
      touch(p);
      emit('point.evidence_recorded', p.id, { evidence } as never, WEB_USER);
      return json({ ...detail(p), assessment });
    }
    if ((m = sub.match(/^\/points\/([^/]+)\/scores\/([A-Z])\/review$/)) && method === 'POST') {
      const p = state.points.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'point.not_found', 'Research point not found.');
      const dim = m[2] as ScoreDimension;
      const b = body as ScoreReviewRequest;
      if (b?.revision !== undefined && b.revision !== p.revision) return error(409, 'conflict', `${p.id} was changed elsewhere.`);
      const score = p.scores[dim];
      if (!score || score.value === null) return error(409, 'point.score_review_refused', 'This dimension has no score yet.', { reason: 'not_scored' });
      if (p.legacy_scores) return error(409, 'point.score_review_refused', 'Re-score the point first.', { reason: 'legacy_scores' });
      if (!score.needs_human_review) return error(409, 'point.score_review_refused', 'The judges agree on this score.', { reason: 'not_flagged' });
      if (!b?.note?.trim()) return error(422, 'validation_failed', 'A note is required.');
      const value = typeof b.value === 'number' ? b.value : score.value;
      p.scores = {
        ...p.scores,
        [dim]: { ...score, value, needs_human_review: false, human_review: { value, previous_value: score.value, note: b.note.trim(), actor: WEB_USER, ts: now() } },
      };
      touch(p);
      emit('point.score_reviewed', p.id, { dimension: dim, value, previous_value: score.value, note: b.note.trim() }, WEB_USER);
      return json(detail(p));
    }
    if ((m = sub.match(/^\/points\/([^/]+)\/fixes\/([^/]+)$/)) && method === 'POST') {
      const p = state.points.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'point.not_found', 'Research point not found.');
      if (state.workspaces[0]!.read_only) return error(423, 'workspace.read_only', 'This workspace is read-only.');
      const b = (body ?? {}) as { done: boolean; revision?: number };
      if (b.revision !== undefined && b.revision !== p.revision) {
        return error(409, 'conflict', `${p.id} was changed elsewhere (revision ${p.revision}, request had ${b.revision}).`, {
          expected: b.revision,
          actual: p.revision,
        });
      }
      const refused = (reason: string) => error(409, 'point.fix_refused', `cannot mark this item (${reason})`, { reason });
      if (p.status === 'queued' || p.status === 'verifying') return refused('busy');
      if (!p.reasoning_check) return refused('no_check');
      const defect = p.reasoning_check.defects.find((d) => d.id === decodeURIComponent(m![2]!));
      if (!defect) return refused('no_such_item');
      if (defect.state !== 'todo') return refused('not_a_fix');
      defect.done = b.done === true;
      touch(p);
      emit('point.fix_marked', p.id, { defect_id: defect.id, done: defect.done }, WEB_USER);
      return json(detail(p));
    }
    if (sub === '/points:assess' && method === 'POST') {
      // routes/jobs.py assess_points: verified-or-later points with current scores; targets per point
      const b = (body ?? {}) as { ids?: string[]; targets?: string[]; dry_run?: boolean };
      const profileIds = new Set(state.venues.profiles.map((x) => x.id));
      const unknown = (b.targets ?? []).filter((x) => !profileIds.has(x));
      if (unknown.length > 0) return error(404, 'venues.not_found', `No venue profile matches '${unknown[0]}'.`, { target: unknown[0], unknown });
      const assessable = ['verified', 'below_bar', 'inconclusive', 'selected', 'in_progress', 'completed'];
      const skipped: Record<string, string> = {};
      const ids: string[] = [];
      const perPoint: Record<string, string[]> = {};
      for (const id of b.ids ?? []) {
        const p = state.points.find((x) => x.id === id);
        if (!p) skipped[id] = 'not_found';
        else if (p.status === 'archived' || p.status === 'rejected') skipped[id] = p.status;
        else if (p.status === 'queued' || p.status === 'verifying') skipped[id] = 'verifying';
        else if (!assessable.includes(p.status)) skipped[id] = 'not_verified';
        else if (p.legacy_scores) skipped[id] = 'legacy_scores';
        else {
          ids.push(id);
          // assess_job.default_targets: the primary venue, the venue the user gave with the point, then the targets
          const defaults = [p.primary_venue, p.user_inputs?.venue, ...targets().map((x) => x.id)].filter(
            (x): x is string => !!x && profileIds.has(x),
          );
          perPoint[id] = b.targets?.length ? [...b.targets] : [...new Set(defaults)];
        }
      }
      if (b.dry_run) return json({ point_ids: ids, skipped, targets: perPoint });
      if (ids.length === 0) return error(422, 'points.nothing_to_assess', 'There is no research point to assess.', { skipped });
      return json(newJob('assess', { point_ids: ids, ...(b.targets?.length ? { targets: b.targets } : {}), trigger: 'user' }), 202);
    }
    if (sub === '/points:rescore' && method === 'POST') {
      const b = (body ?? {}) as { ids?: string[]; dry_run?: boolean };
      const wanted = b.ids ?? state.points.filter((x) => x.legacy_scores).map((x) => x.id);
      const skipped: Record<string, string> = {};
      const ids: string[] = [];
      for (const id of wanted) {
        const p = state.points.find((x) => x.id === id);
        if (!p) skipped[id] = 'not_found';
        else if (p.status === 'archived' || p.status === 'verifying') skipped[id] = p.status;
        else if (!p.legacy_scores) skipped[id] = 'current_rubric';
        else ids.push(id);
      }
      if (b.dry_run) {
        const currency = state.config.budget?.currency ?? 'CNY';
        return json({
          point_ids: ids,
          skipped,
          estimate: { points: ids.length, judges: 3, amount: ids.length * 0.6, per_point: 0.6, currency, basis: { judge: 'ledger', novelty_critic: 'ledger' } },
        });
      }
      if (ids.length === 0) return error(422, 'points.nothing_to_rescore', 'There is no research point to re-score.', { skipped });
      return json(newJob('rescore', { point_ids: ids }), 202);
    }
    if ((m = sub.match(/^\/points\/([^/]+)\/([a-z_]+)$/)) && method === 'POST') {
      const p = state.points.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'point.not_found', 'Research point not found.');
      const b = body as PointActionRequest;
      if (b?.revision !== p.revision) {
        return error(409, 'conflict', `${p.id} was changed elsewhere (revision ${p.revision}, request had ${b?.revision}).`, {
          expected: b?.revision,
          actual: p.revision,
        });
      }
      const failed = pointAction(p, m[2] as PointAction, b);
      if (failed) return failed;
      if (m[2] === 'select') {
        // routes/points.py: the answer says whether the fine assessment starts (plan D11a)
        const profile = state.venues.profiles.find((x) => x.id === p.primary_venue);
        const on = (state.config.venues as { assess_on_select?: boolean } | undefined)?.assess_on_select ?? true;
        const fine = !on
          ? { target: profile ? p.primary_venue : null, planned: false, reason: 'disabled' }
          : !profile
            ? { target: null, planned: false, reason: 'venue_not_found' }
            : profile.kind !== 'venue'
              ? { target: p.primary_venue, planned: false, reason: 'tier_target' }
              : p.legacy_scores
                ? { target: p.primary_venue, planned: false, reason: 'legacy_scores' }
                : { target: p.primary_venue, planned: true, reason: null };
        return json({ ...detail(p), fine_assessment: fine });
      }
      return json(detail(p));
    }

    if (sub === '/points:verify' && method === 'POST') {
      if (state.workspaces[0]!.read_only) return error(423, 'workspace.read_only', 'This workspace is read-only.');
      const b = body as { ids?: string[]; depth?: string; revise?: boolean };
      const ids = b?.ids ?? [];
      if (b?.revise) {
        for (const id of ids) {
          const p = state.points.find((x) => x.id === id);
          if (!p) return error(404, 'point.not_found', `research point ${id} does not exist`, { point_id: id });
          const reason = reviseRefusalReason(p, true);
          if (reason) return error(409, 'point.revise_refused', `research point ${id} cannot be revised (${reason})`, { point_id: id, reason });
        }
      }
      for (const id of ids) state.ratings.touched.add(id);
      const job = newJob('verify', {
        point_ids: ids,
        ...(b?.depth ? { depth: b.depth } : {}),
        ...(b?.revise ? { revise: true } : {}),
      });
      if (b?.revise) {
        for (const id of ids) {
          const p = state.points.find((x) => x.id === id);
          if (p && p.status !== 'verifying') {
            if (p.status !== 'queued') {
              const from = p.status;
              const core = from === 'inconclusive' ? 'retry' : 'recheck';
              p.status = 'queued';
              p.flags = { ...p.flags, stale: false };
              touch(p, { action: core, from, to: 'queued' });
              emit('point.transitioned', p.id, { from, to: 'queued', action: core, reason: 'revise_requested' }, WEB_USER);
            }
            p.status = 'verifying';
            touch(p, { action: 'start_verify', from: 'queued', to: 'verifying' });
            emit('point.transitioned', p.id, { from: 'queued', to: 'verifying', action: 'start_verify' }, { kind: 'system', id: 'verify' });
          }
        }
      }
      return json(job, 202);
    }

    if (sub === '/questions' && method === 'GET') {
      const status = query.get('status') ?? 'open';
      return json({ items: state.questions.filter((q) => status === 'all' || q.status === status) });
    }
    if ((m = sub.match(/^\/questions\/([^/]+)\/answer$/)) && method === 'POST') {
      const q = state.questions.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!q) return error(404, 'question.not_found', 'Question not found.');
      if (q.status !== 'open') return error(409, 'question.not_open', 'This question was already answered or cancelled.');
      const b = body as AnswerRequest;
      if (!b?.answer?.trim()) return error(422, 'validation_failed', 'An answer is required.');
      Object.assign(q, { status: 'answered', answer: b.answer, option_index: b.option_index ?? null, answered_at: now() });
      if (q.point_id && !state.questions.some((x) => x.status === 'open' && x.blocking && x.point_id === q.point_id)) {
        const p = state.points.find((x) => x.id === q.point_id);
        if (p) {
          p.flags = { ...p.flags, needs_input: false };
          p.revision += 1;
        }
      }
      emit('question.answered', q.id, { answer: b.answer, answered_by: 'user', job_ids: q.job_id ? [q.job_id] : [], blocking: q.blocking, point_id: q.point_id ?? null }, { kind: 'user', id: 'web' });
      return json(q);
    }

    if (sub === '/jobs' && method === 'GET') {
      const kind = query.get('kind');
      const via = query.get('via');
      return json({ items: state.jobs.filter((j) => (!kind || j.kind === kind) && (!via || (j.delegation?.via ?? 'user') === via)) });
    }
    if (sub === '/jobs' && method === 'POST') {
      const b = body as { kind: Job['kind']; params: Record<string, unknown> };
      if (b.kind === 'explore' && state.jobs.some((j) => j.kind === 'explore' && ACTIVE_JOB_STATES.includes(j.state))) {
        return error(409, 'job.already_running', 'An exploration is already running in this workspace.', { job_id: state.jobs.find((j) => j.kind === 'explore' && ACTIVE_JOB_STATES.includes(j.state))?.id });
      }
      return json(newJob(b.kind, b.params ?? {}), 202);
    }
    if ((m = sub.match(/^\/jobs\/([^/]+)$/)) && method === 'GET') {
      const j = state.jobs.find((x) => x.id === decodeURIComponent(m![1]!));
      return j ? json(j) : error(404, 'job.not_found', 'Job not found.');
    }
    if ((m = sub.match(/^\/jobs\/([^/]+)\/report$/)) && method === 'GET') {
      const report = state.reports[decodeURIComponent(m[1]!)];
      return report
        ? new Response(report, { status: 200, headers: { 'Content-Type': 'text/markdown; charset=utf-8' } })
        : error(404, 'report.not_found', 'No report yet.');
    }
    if ((m = sub.match(/^\/jobs\/([^/]+)\/(pause|resume|cancel)$/)) && method === 'POST') {
      const j = state.jobs.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!j) return error(404, 'job.not_found', 'Job not found.');
      const control = m[2] as 'pause' | 'resume' | 'cancel';
      // Same rules as core JobService: terminal jobs refuse, orphaned jobs resume or cancel.
      const allowed =
        control === 'pause'
          ? ['pending', 'running', 'waiting_input'].includes(j.state)
          : control === 'resume'
            ? RESUMABLE_JOB_STATES.includes(j.state)
            : ACTIVE_JOB_STATES.includes(j.state);
      if (!allowed) return error(409, 'job.invalid_transition', `job ${j.id} is ${j.state}`, { job_id: j.id, state: j.state, control });
      if (control === 'resume' && j.reason === 'budget') {
        const jobExhausted = j.progress?.budget != null && j.progress.spent >= j.progress.budget;
        const projectExhausted = state.budget.limit != null && state.budget.spent >= state.budget.limit;
        if (jobExhausted || projectExhausted) {
          const scope = jobExhausted ? 'job' : 'project';
          const spent = jobExhausted ? j.progress!.spent : state.budget.spent;
          const limit = jobExhausted ? j.progress!.budget! : state.budget.limit!;
          const currency = (jobExhausted ? j.progress!.currency : null) ?? state.budget.currency;
          return error(409, 'jobs.budget_exhausted', 'the budget is still used up', { scope, spent, limit, currency });
        }
      }
      const from = j.state;
      const next = { pause: 'paused', resume: 'running', cancel: 'cancelled' } as const;
      j.state = next[control];
      if (j.state === 'running') j.reason = null;
      emit('job.state_changed', j.id, { from, to: j.state });
      return json(j);
    }
    if (sub === '/chat' && method === 'POST') return chat(body as never);
    if (sub === '/events') return error(400, 'mock.sse', 'Use the mock EventSource.');
    return error(404, 'not_found', `No mock route for ${method} ${path}`);
  };

  const fetch: FetchLike = async (input, init) => {
    const url = new URL(input, 'http://orange.mock');
    const method = (init.method ?? 'GET').toUpperCase();
    const path = url.pathname.replace(/^\/api/, '');
    const headers = new Headers(init.headers);
    let body: unknown;
    if (typeof init.body === 'string' && init.body) {
      try {
        body = JSON.parse(init.body);
      } catch {
        body = init.body;
      }
    }
    requests.push({ method, path, query: url.searchParams, headers, body });
    if (options.latencyMs) await new Promise((r) => setTimeout(r, options.latencyMs));
    const failure = failures.findIndex((f) => f.method === method && f.path.test(path));
    if (failure >= 0) return failures.splice(failure, 1)[0]!.response();
    if (method !== 'GET' && headers.get('X-Orange-Client') !== 'web') {
      return error(403, 'permission_denied', 'Missing X-Orange-Client header.');
    }
    return handle(method, path, url.searchParams, body);
  };

  const eventSource: EventSourceFactory = (url) => new MockEventSource(url, sources);

  // -- dev simulation ----------------------------------------------------------------------------
  // [role, activity_key, free text in the agent language]
  const ACTIVITIES = [
    ['explorer.gap', 'exploring', 'Generating idea cards'],
    ['explorer.transfer', 'exploring', 'Generating idea cards'],
    ['explorer.data', 'exploring', 'Generating idea cards'],
    ['novelty_critic', 'screening', 'Checking novelty against retrieved literature'],
    ['judge', 'scoring', 'Scoring candidates on the rubric'],
    ['venue_assessor', 'assessing', 'Assessing fit with target venues'],
  ] as const;
  const PHASES = ['exploring', 'deduplicating', 'screening', 'scoring', 'verifying', 'assessing'];
  let tick = 0;
  const timer = options.simulate
    ? setInterval(() => {
        tick += 1;
        for (const j of state.jobs) {
          if (j.state !== 'running' || !j.progress) continue;
          const p: JobProgress = { ...j.progress };
          p.spent = Math.round((p.spent + 0.35 + Math.random() * 0.4) * 100) / 100;
          p.phase = PHASES[tick % PHASES.length]!;
          p.agents = [0, 1, 2].map((k) => {
            const [role, activity_key, activity] = ACTIVITIES[(tick + k) % ACTIVITIES.length]!;
            return { role, activity_key, activity };
          });
          if (tick % 6 === 0) {
            if (p.round < p.max_rounds) p.round += 1;
            p.points_added += 1;
          }
          if (tick % 9 === 0) p.points_dropped += 1;
          j.progress = p;
          if (j.kind !== 'explore' && tick % 4 === 0) {
            j.state = 'completed';
            j.has_report = true;
            state.reports[j.id] = `# ${j.kind} report\n\nFinished in the mock backend.`;
            emit('job.state_changed', j.id, { from: 'running', to: 'completed' });
            continue;
          }
          emit('job.progress', j.id, { progress: p, state: j.state });
          if (tick % 3 === 0) {
            state.budget = { ...state.budget, spent: Math.round((state.budget.spent + 0.5) * 100) / 100 };
            emit('budget.charged', j.id, { cost_usd: 0.07, role: 'explorer', model: 'mock:explorer', job_id: j.id, point_id: null });
          }
        }
      }, 3000)
    : undefined;

  return {
    state,
    /** State of the "Data & figures" mock (datasets, manifest, figures, tables). */
    results: results.state,
    /** State of the chat-conversation and skills mock. */
    chatSkills: chatSkills.state,
    /** State of the experiment-data mock (curves, records, external-review flags). */
    runs: runs.state,
    requests,
    fetch,
    eventSource,
    sources,
    emit,
    /** Complete the direction analyses started by PUT /direction (tests; dev mode does it after 2.5 s). */
    finishAnalyses,
    /** Add an interrupted job whose workspace folder was unreachable (`GET /jobs/orphaned`). */
    addOrphan(entry: OrphanedJob) {
      orphans.push(entry);
    },
    /** Make the next matching request fail with `status` and an error envelope (tests). */
    failNext(method: string, path: RegExp, status: number, code = 'conflict', message = 'Changed elsewhere', details: Record<string, unknown> = {}) {
      failures.push({ method, path, response: () => error(status, code, message, details) });
    },
    stop() {
      if (timer) clearInterval(timer);
    },
  };
}

export type MockBackend = ReturnType<typeof createMockBackend>;

function mockDecodeBase64Utf8(b64: string): string | null {
  try {
    const clean = b64.replace(/\s+/g, '');
    const bin = atob(clean);
    const bytes = new Uint8Array(bin.length);
    for (let i = 0; i < bin.length; i += 1) bytes[i] = bin.charCodeAt(i);
    return new TextDecoder('utf-8').decode(bytes);
  } catch {
    return null;
  }
}

function mockParseReferenceImport(
  contentBase64: string,
  library: readonly ReferenceEntry[],
): { preview: ReferenceImportPreview } | { error: Response } {
  const text = mockDecodeBase64Utf8(contentBase64);
  if (text === null) {
    return {
      error: error(422, 'references.import_unreadable', 'invalid base64', { reason: 'invalid_base64' }),
    };
  }
  const normalized = text.replace(/\r\n/g, '\n').replace(/\r/g, '\n');
  if (!normalized.trim()) {
    return { error: error(422, 'references.import_unreadable', 'empty', { reason: 'empty' }) };
  }
  if (/^[ \t]*\[?\d+[\].][^\n]*\[(?:J|D|C|M|N|S|P|R|J\/OL|EB\/OL)\]/m.test(normalized)) {
    return {
      error: error(422, 'references.import_unreadable', 'formatted list', { reason: 'formatted_list' }),
    };
  }
  if (!/^[ \t]*TY {1,2}- /m.test(normalized)) {
    return {
      error: error(422, 'references.import_unreadable', 'unrecognised', { reason: 'unrecognised' }),
    };
  }

  const lines = normalized.split('\n');
  const rawRecords: {
    line: number;
    fields: Record<string, string[]>;
    notes: number;
    attachments: number;
  }[] = [];
  let cur: { line: number; fields: Record<string, string[]>; notes: number; attachments: number } | null = null;
  lines.forEach((line, idx) => {
    const m = /^[ \t]*([A-Z][A-Z0-9]) {1,2}- ?(.*)$/.exec(line);
    if (!m) return;
    const [, tag, val] = m;
    if (tag === 'TY') {
      if (cur) rawRecords.push(cur);
      cur = { line: idx + 1, fields: { TY: [val.trim()] }, notes: 0, attachments: 0 };
    } else if (tag === 'ER') {
      if (cur) {
        rawRecords.push(cur);
        cur = null;
      }
    } else if (cur) {
      if (tag === 'N1') cur.notes += 1;
      else if (tag && /^L[1-4]$/.test(tag)) cur.attachments += 1;
      else if (tag) (cur.fields[tag] ??= []).push(val.trim());
    }
  });
  if (cur) rawRecords.push(cur);
  if (rawRecords.length === 0) {
    return { error: error(422, 'references.import_unreadable', 'no entries', { reason: 'no_entries' }) };
  }

  const seenDois = new Map<string, number>();
  const items: ReferenceImportItem[] = rawRecords.map((rec, i) => {
    const index = i + 1;
    const title = (rec.fields.TI?.[0] ?? rec.fields.T1?.[0] ?? '').trim();
    const rawAuthors = [...(rec.fields.AU ?? []), ...(rec.fields.A1 ?? [])].filter(Boolean);
    const authorsIncomplete = rawAuthors.some((a) => /(?:等|et al\.?|others)$/i.test(a));
    const authors = rawAuthors
      .map((a) => a.replace(/(?:,\s*|\s+)(?:et al\.?|others)$/i, '').replace(/等$/, '').trim())
      .filter(Boolean);
    const yearMatch = (rec.fields.PY?.[0] ?? '').match(/(1\d{3}|20\d{2}|21\d{2})/);
    const year = yearMatch ? Number(yearMatch[1]) : null;
    const doi = (rec.fields.DO?.[0] ?? '').trim().toLowerCase() || null;
    const sp = rec.fields.SP?.[0] ?? '';
    const ep = rec.fields.EP?.[0] ?? '';
    const pages = sp && ep ? `${sp}-${ep}` : sp || ep || null;
    const problems: ReferenceImportItem['problems'] = [];
    if (authorsIncomplete) problems.push({ code: 'authors_incomplete', line: rec.line, params: {} });
    if (rec.fields.PY?.[0] && year === null) {
      problems.push({ code: 'bad_year', line: rec.line, params: { value: rec.fields.PY[0] } });
    }
    if (!title) {
      problems.push({ code: 'missing_title', line: rec.line, params: {} });
      return {
        index,
        line: rec.line,
        status: 'invalid',
        type: 'article-journal',
        title: '',
        authors,
        author_count: authors.length,
        authors_incomplete: authorsIncomplete,
        year,
        venue: rec.fields.T2?.[0] ?? null,
        volume: rec.fields.VL?.[0] ?? null,
        issue: rec.fields.IS?.[0] ?? null,
        pages,
        language: null,
        doi,
        arxiv: null,
        pmid: null,
        duplicate: null,
        problems,
      };
    }

    const libMatch = doi
      ? library.find((r) => r.doi?.toLowerCase() === doi)
      : library.find((r) => r.title.toLowerCase() === title.toLowerCase() && r.year === year);
    if (libMatch) {
      return {
        index,
        line: rec.line,
        status: 'duplicate',
        type: 'article-journal',
        title,
        authors,
        author_count: authors.length,
        authors_incomplete: authorsIncomplete,
        year,
        venue: rec.fields.T2?.[0] ?? rec.fields.PB?.[0] ?? null,
        volume: rec.fields.VL?.[0] ?? null,
        issue: rec.fields.IS?.[0] ?? null,
        pages,
        language: null,
        doi,
        arxiv: null,
        pmid: null,
        duplicate: {
          in: 'library',
          citekey: libMatch.citekey,
          index: null,
          by: doi ? 'doi' : 'title',
          title: libMatch.title,
        },
        problems,
      };
    }
    if (doi && seenDois.has(doi)) {
      return {
        index,
        line: rec.line,
        status: 'duplicate',
        type: 'article-journal',
        title,
        authors,
        author_count: authors.length,
        authors_incomplete: authorsIncomplete,
        year,
        venue: rec.fields.T2?.[0] ?? null,
        volume: rec.fields.VL?.[0] ?? null,
        issue: rec.fields.IS?.[0] ?? null,
        pages,
        language: null,
        doi,
        arxiv: null,
        pmid: null,
        duplicate: { in: 'file', citekey: null, index: seenDois.get(doi)!, by: 'doi', title },
        problems,
      };
    }
    if (doi) seenDois.set(doi, index);

    return {
      index,
      line: rec.line,
      status: 'new',
      type: rec.fields.TY?.[0] === 'THES' ? 'thesis' : 'article-journal',
      title,
      authors,
      author_count: authors.length,
      authors_incomplete: authorsIncomplete,
      year,
      venue: rec.fields.T2?.[0] ?? rec.fields.PB?.[0] ?? null,
      volume: rec.fields.VL?.[0] ?? null,
      issue: rec.fields.IS?.[0] ?? null,
      pages,
      language: /[\u4e00-\u9fff]/.test(title) ? 'zh' : 'en',
      doi,
      arxiv: null,
      pmid: null,
      duplicate: null,
      problems,
    };
  });

  const preview: ReferenceImportPreview = {
    sha256: fakeSha(normalized),
    format: 'ris',
    encoding: 'utf-8',
    counts: {
      total: items.length,
      new: items.filter((i) => i.status === 'new').length,
      duplicate: items.filter((i) => i.status === 'duplicate').length,
      invalid: items.filter((i) => i.status === 'invalid').length,
    },
    ignored: {
      notes: rawRecords.reduce((s, r) => s + r.notes, 0),
      attachments: rawRecords.reduce((s, r) => s + r.attachments, 0),
    },
    problems: [],
    items,
  };
  return { preview };
}
