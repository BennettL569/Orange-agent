/**
 * Fetch wrapper for the Orange REST API (ARCHITECTURE.md §7).
 *
 * - base URL `/api` (same origin as the web app), `credentials: 'same-origin'` (session cookie);
 * - `X-Orange-Client: web` on every mutating request (POST / PUT / PATCH / DELETE), CSRF control;
 * - non-2xx responses become a typed {@link ApiError} built from the error envelope
 *   `{"error": {"code", "message", "details"}}`.
 *
 * All endpoint calls live here so that swapping the hand-written types for generated ones only
 * touches `types.ts` and this file.
 */

import type {
  AcceptPaperFormatRequest,
  AcceptReviewRequest,
  AddPaperTemplateRequest,
  AddPointRequest,
  AddReferenceRequest,
  AddReferenceResult,
  CheckRetractionsRequest,
  FetchFulltextRequest,
  FromPointsItem,
  FulltextText,
  ImportReferencesRequest,
  ReferenceEntry,
  ReferenceFulltext,
  ReferenceImportPreview,
  ReferenceImportResult,
  ReferenceList,
  ReferenceStatusFilter,
  RetractionReport,
  VerifyReferencesResult,
  ConfirmPointRequest,
  ImportPointsRequest,
  PointPatch,
  PointSyncResult,
  UploadedPointPdf,
  UploadPointPdfRequest,
  AssessPlan,
  AssessRequest,
  EvidenceAssessment,
  EvidencePreview,
  EvidenceRequest,
  AddProviderRequest,
  EditProviderRequest,
  TestProviderRequest,
  AiUseView,
  AnswerRequest,
  ApiInfo,
  AppConfig,
  AppConfigPatch,
  AttachChatFileRequest,
  BuildLog,
  BuildResultResponse,
  BudgetReport,
  BudgetReportQuery,
  BudgetSummary,
  ChatAttachment,
  ChatAttachmentsResponse,
  ConversationSummary,
  ConversationView,
  RenameConversationRequest,
  SkillInfo,
  SkillsResponse,
  SkillScope,
  BuiltinOverrideStatus,
  BuiltinUpdateDiff,
  SkillScripts,
  OverrideSkillRequest,
  KeepSkillRequest,
  ConfirmScriptsRequest,
  CacheInfo,
  CacheLocationKind,
  CacheMoveResult,
  ChartRequest,
  ComputeBackend,
  ComputeBackendsResponse,
  ComputeCheckReport,
  CiteReport,
  CiteSupportPaperRequest,
  CiteSupportView,
  ConfigPatch,
  ConnectionTestResult,
  CrashReport,
  CrashReportList,
  CreatePaperRequest,
  DataFlowReport,
  DataManifestStatus,
  Dataset,
  DatasetOutcome,
  DatasetRehashResult,
  DatasetsResponse,
  Direction,
  ErrorEnvelope,
  Experiment,
  ExternalReviewPlan,
  ExternalReviewRequest,
  ExternalReviewResult,
  FigureInfo,
  ImportCcfFileRequest,
  ImportDatasetRequest,
  ImportRankListRequest,
  ImportRunRequest,
  ImportRunResult,
  HistoryList,
  HistoryListQuery,
  Job,
  JobControl,
  JobKind,
  JobVia,
  JudgementView,
  LedgerQuery,
  LedgerResponse,
  LintReport,
  ListResponse,
  MarkPaperRequest,
  MarkRunRequest,
  ModelInfo,
  ModelRouting,
  NextToRate,
  OpenWorkspaceRequest,
  OrphanedJob,
  OutlineActionRequest,
  OutlineView,
  PackRequest,
  PackResult,
  Paper,
  PaperDetail,
  PaperFormatRequest,
  PaperGate,
  PaperSection,
  PaperSectionSource,
  PaperTemplate,
  PaperTemplateDetail,
  PaperValuesView,
  PaperWordResult,
  PlanPage,
  PlanVerdictRequest,
  LockPlanRequest,
  MatchPlanRequest,
  SavePlanRequest,
  ExportPaperWordRequest,
  ExploreDepth,
  PointAction,
  PointActionRequest,
  PointListQuery,
  PointSummary,
  ProjectConfig,
  PermissionsReport,
  ProviderInfo,
  ProviderModels,
  ProviderUsage,
  PutDirectionRequest,
  PutRoutingRequest,
  Question,
  QuestionStatus,
  RaiseBudgetRequest,
  RaiseBudgetResponse,
  RankDownloadResponse,
  RankImportResponse,
  RankList,
  RankListsResponse,
  RankLookupResponse,
  RateRequest,
  RatingResult,
  ReferenceProposal,
  RegisterDatasetRequest,
  RegisterFigureRequest,
  RemoveWorkspaceResult,
  ReproRequest,
  ReproResult,
  RescorePlan,
  RescoreRequest,
  ResearchPoint,
  ReviewPaperRequest,
  ReviewRoundDetail,
  ReviewRoundsResponse,
  RollbackPreview,
  RollbackResult,
  RunCurves,
  RunDetail,
  RunListQuery,
  RunSummary,
  SaveApiRequest,
  SaveOutlineRequest,
  SaveComputeBackendRequest,
  ScoreDimension,
  ScoreReviewRequest,
  SelectSubDirectionsRequest,
  SetProviderKeyRequest,
  SkipRatingRequest,
  StartJobRequest,
  TableInfo,
  TableRequest,
  UpdateDatasetRequest,
  UpdatesInfo,
  VenuesResponse,
  VenueFactsResponse,
  DraftProfileBody,
  ImportProfileBody,
  OwnProfileDetail,
  OwnProfileLayer,
  ProfileDraft,
  ProfileFile,
  ProfileLayer,
  SaveProfileBody,
  VersionInfo,
  WorkspaceId,
  WorkspaceRef,
  WorkspaceSummary,
  WritePaperRequest,
} from './types';
import type { JsonResponse } from './contract';
import {
  normalizeLedgerResponse,
  normalizePaperValuesView,
  normalizePoint,
  normalizeRunCurves,
  normalizeRunDetail,
  toPointRow,
  type PointRow,
} from './normalize';

/** Raw point bodies as the schema declares them (loose objects; normalize.ts makes them safe). */
type RawPoint = JsonResponse<'/api/workspaces/{ws}/points/{pid}', 'get'>;
type RawPointAction = JsonResponse<'/api/workspaces/{ws}/points/{pid}/{action}', 'post'>;

export const CLIENT_HEADER = 'X-Orange-Client';
export const CLIENT_ID = 'web';
export const DEFAULT_BASE_URL = '/api';
/** API major version this client was written for (`GET /version` → `api_version`); raised together with the server's. */
export const SUPPORTED_API_VERSION = 4;

const MUTATING_METHODS = new Set(['POST', 'PUT', 'PATCH', 'DELETE']);

export type HttpMethod = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';
export type FetchLike = (input: string, init: RequestInit) => Promise<Response>;

/** A failed API call. `status` is 0 for network failures. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: string;
  readonly details: Record<string, unknown>;

  constructor(status: number, code: string, message: string, details: Record<string, unknown> = {}) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details;
  }

  /**
   * Optimistic-concurrency conflict (stale `revision`): "changed elsewhere — refresh". Only the
   * core base code `conflict` means that; other 409s (`point.invalid_transition`,
   * `question.not_open`, `models.provider_exists`, `job.already_running`, …) are ordinary errors
   * with their own message (`errors.<code>`).
   */
  get isConflict(): boolean {
    return this.status === 409 && this.code === 'conflict';
  }

  get isUnauthorized(): boolean {
    return this.status === 401;
  }

  get isNetwork(): boolean {
    return this.status === 0;
  }
}

export function isApiError(value: unknown): value is ApiError {
  return value instanceof ApiError;
}

function isEnvelope(value: unknown): value is ErrorEnvelope {
  if (typeof value !== 'object' || value === null || !('error' in value)) return false;
  const err = (value as { error: unknown }).error;
  return typeof err === 'object' && err !== null && typeof (err as { code?: unknown }).code === 'string';
}

/** Build an {@link ApiError} from a non-2xx response (envelope, FastAPI `{detail}`, or plain text). */
export async function errorFromResponse(res: Response): Promise<ApiError> {
  let text = '';
  try {
    text = await res.text();
  } catch {
    /* body unreadable */
  }
  if (text) {
    try {
      const body: unknown = JSON.parse(text);
      if (isEnvelope(body)) {
        return new ApiError(res.status, body.error.code, body.error.message ?? '', body.error.details ?? {});
      }
      if (typeof body === 'object' && body !== null && 'detail' in body) {
        const detail = (body as { detail: unknown }).detail;
        return new ApiError(
          res.status,
          defaultCode(res.status),
          typeof detail === 'string' ? detail : res.statusText || `HTTP ${res.status}`,
          { detail },
        );
      }
    } catch {
      /* not JSON */
    }
  }
  return new ApiError(res.status, defaultCode(res.status), text.slice(0, 300) || res.statusText || `HTTP ${res.status}`);
}

function defaultCode(status: number): string {
  switch (status) {
    case 401:
      return 'unauthorized';
    case 403:
      return 'permission_denied';
    case 404:
      return 'not_found';
    case 409:
      return 'conflict';
    case 422:
      return 'validation_failed';
    default:
      return `http_${status}`;
  }
}

export type Query = Record<string, string | number | boolean | string[] | null | undefined>;

export function buildUrl(baseUrl: string, path: string, query?: Query): string {
  const base = baseUrl.endsWith('/') ? baseUrl.slice(0, -1) : baseUrl;
  let url = `${base}${path.startsWith('/') ? path : `/${path}`}`;
  if (query) {
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(query)) {
      if (value === undefined || value === null) continue;
      if (Array.isArray(value)) {
        for (const v of value) params.append(key, v);
      } else {
        params.append(key, String(value));
      }
    }
    const qs = params.toString();
    if (qs) url += `?${qs}`;
  }
  return url;
}

/** Which sheet of an experiment plan, in which language. */
export interface PlanSheetQuery {
  version?: number;
  draft?: boolean;
  locale: string;
}

export interface RequestOptions {
  body?: unknown;
  query?: Query;
  /** Expect a text body (e.g. markdown) instead of JSON. */
  text?: boolean;
  signal?: AbortSignal;
}

export interface ClientOptions {
  baseUrl?: string;
  /** Custom fetch (mock layer, tests). Defaults to the global `fetch`, resolved at call time. */
  fetch?: FetchLike;
  /** Called for every 401 before the error is thrown (the app shows the "run orange web" page). */
  onUnauthorized?: (error: ApiError) => void;
}

const seg = (value: string) => encodeURIComponent(value);

function unwrapList<T>(body: ListResponse<T> | T[]): T[] {
  if (Array.isArray(body)) return body;
  return body?.items ?? [];
}

/** `venue/slug` → the two path segments of the profile routes. */
const profilePath = (id: string) => id.split('/').map(encodeURIComponent).join('/');

export function createClient(options: ClientOptions = {}) {
  const baseUrl = options.baseUrl ?? DEFAULT_BASE_URL;
  const doFetch: FetchLike = (input, init) => (options.fetch ?? globalThis.fetch)(input, init);

  async function request<T>(method: HttpMethod, path: string, opts: RequestOptions = {}): Promise<T> {
    const headers: Record<string, string> = {
      Accept: opts.text ? 'text/markdown, text/plain, application/json' : 'application/json',
    };
    if (MUTATING_METHODS.has(method)) headers[CLIENT_HEADER] = CLIENT_ID;
    const init: RequestInit = { method, headers, credentials: 'same-origin', signal: opts.signal };
    if (opts.body !== undefined) {
      headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(opts.body);
    }
    let res: Response;
    try {
      res = await doFetch(buildUrl(baseUrl, path, opts.query), init);
    } catch (err) {
      if (err instanceof DOMException && err.name === 'AbortError') throw err;
      throw new ApiError(0, 'network', err instanceof Error ? err.message : String(err));
    }
    if (!res.ok) {
      const error = await errorFromResponse(res);
      if (error.isUnauthorized) options.onUnauthorized?.(error);
      throw error;
    }
    if (res.status === 204) return undefined as T;
    if (opts.text) {
      const type = res.headers.get('Content-Type') ?? '';
      if (type.includes('application/json')) {
        const body = (await res.json()) as { markdown?: string; text?: string } | string;
        return (typeof body === 'string' ? body : (body.markdown ?? body.text ?? '')) as T;
      }
      return (await res.text()) as T;
    }
    const text = await res.text();
    return (text ? JSON.parse(text) : undefined) as T;
  }

  const ws = (id: WorkspaceId) => `/workspaces/${seg(id)}`;

  return {
    baseUrl,
    request,

    // -- meta & auth -------------------------------------------------------------------------
    version: () => request<VersionInfo>('GET', '/version'),
    /** Exchange the one-time code printed by `orange web` for an HttpOnly session cookie. */
    createSession: (code: string) => request<void>('POST', '/auth/session', { body: { code } }),
    /** Sign out: the server forgets the session and clears the cookie. */
    deleteSession: () => request<void>('DELETE', '/auth/session'),

    // -- app config (~/.orange/config.toml; never contains secrets) ------------------------------
    getAppConfig: () => request<AppConfig>('GET', '/config'),
    /** Deep-merge patch (objects merge, lists replace); returns the updated app config. */
    patchAppConfig: (patch: AppConfigPatch) => request<AppConfig>('PATCH', '/config', { body: patch }),

    // -- updates (plan §5.16; the server never installs: `orange self update` does) -------------
    /** Installed version, update settings and the last check's result (no network). */
    getUpdates: () => request<UpdatesInfo>('GET', '/updates'),
    /** Read the release list now (409 `updates.offline` in demo mode; 502 when it cannot be read). */
    checkUpdates: () => request<UpdatesInfo>('POST', '/updates/check', { body: {} }),

    // -- workspaces ----------------------------------------------------------------------------
    listWorkspaces: async () => unwrapList(await request<ListResponse<WorkspaceRef>>('GET', '/workspaces')),
    openWorkspace: (body: OpenWorkspaceRequest) => request<WorkspaceRef>('POST', '/workspaces', { body }),
    removeWorkspace: (id: WorkspaceId, path?: string, cancelJobs?: boolean) =>
      request<RemoveWorkspaceResult>('DELETE', ws(id), { query: { path, cancel_jobs: cancelJobs } }),
    /** Jobs whose workspace folder could not be reached when the server recovered them. */
    listOrphanedJobs: async () => unwrapList(await request<ListResponse<OrphanedJob>>('GET', '/jobs/orphaned')),
    /** `resume` (the folder must be reachable again) or `abandon` an orphaned job. */
    decideOrphanedJob: (workspaceId: WorkspaceId, jid: string, decision: 'resume' | 'abandon') =>
      request<OrphanedJob>('POST', `/jobs/orphaned/${seg(workspaceId)}/${seg(jid)}/${decision}`, { body: {} }),
    getWorkspace: (id: WorkspaceId) => request<WorkspaceSummary>('GET', ws(id)),
    getConfig: (id: WorkspaceId) => request<ProjectConfig>('GET', `${ws(id)}/config`),
    patchConfig: (id: WorkspaceId, patch: ConfigPatch) =>
      request<ProjectConfig>('PATCH', `${ws(id)}/config`, { body: patch }),

    // -- storage / cache -----------------------------------------------------------------------
    getCache: (id: WorkspaceId) => request<CacheInfo>('GET', `${ws(id)}/cache`),
    moveCache: (id: WorkspaceId, to: CacheLocationKind) =>
      request<CacheMoveResult>('POST', `${ws(id)}/cache/move`, { body: { to } }),

    // -- version history & rollback ------------------------------------------------------------
    listHistory: (id: WorkspaceId, query: HistoryListQuery = {}) =>
      request<HistoryList>('GET', `${ws(id)}/history`, { query: { limit: query.limit, skip: query.skip } }),
    previewRollback: (id: WorkspaceId, commit: string) =>
      request<RollbackPreview>('GET', `${ws(id)}/history/${seg(commit)}`),
    rollback: (id: WorkspaceId, commit: string) =>
      request<RollbackResult>('POST', `${ws(id)}/history/${seg(commit)}/rollback`, { body: { confirm: true } }),

    // -- direction -----------------------------------------------------------------------------
    getDirection: (id: WorkspaceId) => request<Direction>('GET', `${ws(id)}/direction`),
    putDirection: (id: WorkspaceId, body: PutDirectionRequest) =>
      request<Direction>('PUT', `${ws(id)}/direction`, { body }),
    scanDirection: (id: WorkspaceId) => request<Job>('POST', `${ws(id)}/direction/scan`, { body: {} }),
    /** Tick the sub-directions proposed by the domain scan (exploration covers only these). */
    selectSubdirections: (id: WorkspaceId, body: SelectSubDirectionsRequest) =>
      request<Direction>('POST', `${ws(id)}/direction/subdirections`, { body }),

    // -- points --------------------------------------------------------------------------------
    /** Rows are normalised to {@link PointRow} (core `PointSummary` or full points both work). */
    listPoints: async (id: WorkspaceId, query: PointListQuery = {}): Promise<PointRow[]> =>
      unwrapList(
        await request<ListResponse<PointSummary>>('GET', `${ws(id)}/points`, {
          query: { status: query.status, origin: query.origin, archived: query.archived },
        }),
      ).map(toPointRow),
    getPoint: async (id: WorkspaceId, pid: string): Promise<ResearchPoint> =>
      normalizePoint(await request<RawPoint>('GET', `${ws(id)}/points/${seg(pid)}`)),
    addPoint: async (id: WorkspaceId, body: AddPointRequest): Promise<ResearchPoint> =>
      normalizePoint(await request<JsonResponse<'/api/workspaces/{ws}/points', 'post'>>('POST', `${ws(id)}/points`, { body })),
    /** Store one PDF for a point about to be added (≤ 10 MiB); send it as `pdfs: [{name, stored}]`. */
    uploadPointPdf: (id: WorkspaceId, body: UploadPointPdfRequest) =>
      request<UploadedPointPdf>('POST', `${ws(id)}/points:pdf`, { body }),
    /** Edit card fields (`revision` stale → 409 `conflict`); returns the updated point. */
    editPoint: async (id: WorkspaceId, pid: string, revision: number, patch: PointPatch) =>
      normalizePoint(await request<RawPoint>('PATCH', `${ws(id)}/points/${seg(pid)}`, { body: { revision, patch } })),
    /** Import the user's edits of `point.md` (nothing is written on conflicts). */
    syncPoint: async (id: WorkspaceId, pid: string): Promise<PointSyncResult> => {
      const res = await request<{ result: PointSyncResult['result']; point: unknown }>(
        'POST',
        `${ws(id)}/points/${seg(pid)}/sync`,
        { body: {} },
      );
      return { result: res.result ?? {}, point: normalizePoint(res.point) };
    },
    /** Confirm a card draft (`draft` → `unverified`, queued with `verify_mode = "auto"`). */
    confirmPoint: async (id: WorkspaceId, pid: string, body: ConfirmPointRequest = {}) =>
      normalizePoint(await request<RawPoint>('POST', `${ws(id)}/points/${seg(pid)}/confirm`, { body })),
    /** Import research ideas from notes / a PDF as card drafts: the `draft` Job (202). */
    importPoints: (id: WorkspaceId, body: ImportPointsRequest) =>
      request<Job>('POST', `${ws(id)}/points:import`, { body }),
    /** Returns the updated point (or `null` when the server answers 204, e.g. after a purge). */
    pointAction: async (id: WorkspaceId, pid: string, action: PointAction, body: PointActionRequest) => {
      const res = await request<RawPointAction | undefined>('POST', `${ws(id)}/points/${seg(pid)}/${seg(action)}`, { body });
      return res && typeof res === 'object' ? normalizePoint(res) : null;
    },
    /** What an exploration started now would tell the explorers about the user's opinions. */
    getJudgement: (id: WorkspaceId) => request<JudgementView>('GET', `${ws(id)}/judgement`),
    /** Do not pass on what the user wrote about these points, or pass it on again. */
    withholdNotes: (id: WorkspaceId, ids: string[], withheld: boolean) =>
      request<JudgementView>('POST', `${ws(id)}/judgement:withhold`, { body: { ids, withheld } }),
    /** Whose the opinions from before an import are. */
    claimJudgement: (id: WorkspaceId, mine: boolean) =>
      request<JudgementView>('POST', `${ws(id)}/judgement:claim`, { body: { mine } }),
    /** The next research point to rate blind: nothing in the answer tells Orange's view. */
    getNextRating: (id: WorkspaceId) => request<NextToRate>('GET', `${ws(id)}/ratings/next`),
    /** These research points are on the screen with Orange's score or conclusion. */
    markScoresSeen: (id: WorkspaceId, ids: string[]) => request<void>('POST', `${ws(id)}/ratings:seen`, { body: { ids } }),
    /** Skip one point for good, or the rest of the set; returns what is next. */
    skipRating: (id: WorkspaceId, body: SkipRatingRequest) => request<NextToRate>('POST', `${ws(id)}/ratings:skip`, { body }),
    /** Save the user's answer about a point; the response has Orange's view. */
    ratePoint: (id: WorkspaceId, pid: string, body: RateRequest) =>
      request<RatingResult>('POST', `${ws(id)}/points/${seg(pid)}/rating`, { body }),
    /** One verification job for `ids`; `depth` omitted: the project's `[points] verify_depth`. */
    batchVerify: (id: WorkspaceId, ids: string[], depth?: ExploreDepth, revise?: boolean) =>
      request<Job>('POST', `${ws(id)}/points:verify`, {
        body: { ids, ...(depth ? { depth } : {}), ...(revise ? { revise: true } : {}) },
      }),
    /** Settle a score the judges disagreed on (`needs_human_review`); returns the updated point. */
    reviewScore: async (id: WorkspaceId, pid: string, dimension: ScoreDimension, body: ScoreReviewRequest) =>
      normalizePoint(
        await request<RawPoint>('POST', `${ws(id)}/points/${seg(pid)}/scores/${seg(dimension)}/review`, { body }),
      ),
    /** Tick or untick one to-do item of the reasoning check; returns the updated point. */
    markFix: async (id: WorkspaceId, pid: string, defectId: string, body: { done: boolean; revision?: number }) =>
      normalizePoint(await request<RawPoint>('POST', `${ws(id)}/points/${seg(pid)}/fixes/${seg(defectId)}`, { body })),
    /** What recording this evidence would do (`dry_run`): writes nothing. */
    previewEvidence: (id: WorkspaceId, pid: string, body: EvidenceRequest) =>
      request<EvidencePreview>('POST', `${ws(id)}/points/${seg(pid)}/evidence`, { body: { ...body, dry_run: true } }),
    /** Record experiment evidence from imported runs; returns the point and what is assessed next. */
    recordEvidence: async (id: WorkspaceId, pid: string, body: EvidenceRequest) => {
      const raw = await request<RawPoint & { assessment: EvidenceAssessment }>('POST', `${ws(id)}/points/${seg(pid)}/evidence`, { body });
      return { point: normalizePoint(raw), assessment: raw.assessment };
    },
    // -- experiment plan (a document: nothing here starts a job); every change answers with the whole view --
    /** The plan, its versions, and its comparison with the imported results; `version` shows an older one. */
    getPlan: (id: WorkspaceId, pid: string, query: { version?: number; locale?: string } = {}) =>
      request<PlanPage>('GET', `${ws(id)}/points/${seg(pid)}/plan`, { query }),
    /** Save the draft as a whole (`null` discards it). */
    savePlan: (id: WorkspaceId, pid: string, body: SavePlanRequest, locale?: string) =>
      request<PlanPage>('PUT', `${ws(id)}/points/${seg(pid)}/plan`, { body, query: { locale } }),
    /** Lock the saved draft as the next version. */
    lockPlan: (id: WorkspaceId, pid: string, body: LockPlanRequest, locale?: string) =>
      request<PlanPage>('POST', `${ws(id)}/points/${seg(pid)}/plan/lock`, { body, query: { locale } }),
    /** Say what runs are in the plan, and which values of the results are a planned metric. */
    matchPlan: (id: WorkspaceId, pid: string, body: MatchPlanRequest, locale?: string) =>
      request<PlanPage>('POST', `${ws(id)}/points/${seg(pid)}/plan/match`, { body, query: { locale } }),
    /** The user's own verdict on what counts as success. */
    judgePlan: (id: WorkspaceId, pid: string, body: PlanVerdictRequest, locale?: string) =>
      request<PlanPage>('POST', `${ws(id)}/points/${seg(pid)}/plan/verdict`, { body, query: { locale } }),
    /** The sheet as Markdown; `draft`: what a lock would lock now. */
    getPlanSheet: (id: WorkspaceId, pid: string, query: PlanSheetQuery) =>
      request<string>('GET', `${ws(id)}/points/${seg(pid)}/plan/export`, { query: { ...query }, text: true }),
    /** Same-origin download URL of the same sheet. */
    planSheetUrl: (id: WorkspaceId, pid: string, query: PlanSheetQuery) =>
      buildUrl(baseUrl, `${ws(id)}/points/${seg(pid)}/plan/export`, { ...query }),
    /** What `assessPoints` would do (`dry_run`): points, skipped ones and each point's targets. */
    assessPlan: (id: WorkspaceId, ids: string[], targets?: string[]) =>
      request<AssessPlan>('POST', `${ws(id)}/points:assess`, { body: { ids, ...(targets ? { targets } : {}), dry_run: true } }),
    /** Fine venue assessment by the judge panel (plan D11a): an `assess` job. */
    assessPoints: (id: WorkspaceId, body: Omit<AssessRequest, 'dry_run'>) =>
      request<Job>('POST', `${ws(id)}/points:assess`, { body: { ...body, dry_run: false } }),
    /** Re-score points of an older rubric: `dry_run` → the plan and estimate, else a Job (202). */
    rescorePlan: (id: WorkspaceId, ids?: string[]) =>
      request<RescorePlan>('POST', `${ws(id)}/points:rescore`, { body: ids ? { ids, dry_run: true } : { dry_run: true } }),
    rescorePoints: (id: WorkspaceId, body: Omit<RescoreRequest, 'dry_run'> = {}) =>
      request<Job>('POST', `${ws(id)}/points:rescore`, { body: { ...body, dry_run: false } }),

    // -- questions -----------------------------------------------------------------------------
    listQuestions: async (id: WorkspaceId, status: QuestionStatus | 'all' = 'open') =>
      unwrapList(await request<ListResponse<Question>>('GET', `${ws(id)}/questions`, { query: { status } })),
    answerQuestion: (id: WorkspaceId, qid: string, body: AnswerRequest) =>
      request<Question>('POST', `${ws(id)}/questions/${seg(qid)}/answer`, { body }),

    // -- jobs ----------------------------------------------------------------------------------
    /** Jobs of the workspace; `via` filters by the delegation ledger (who started them). */
    listJobs: async (id: WorkspaceId, kind?: JobKind, via?: JobVia) =>
      unwrapList(await request<ListResponse<Job>>('GET', `${ws(id)}/jobs`, { query: { kind, via } })),
    startJob: (id: WorkspaceId, body: StartJobRequest) => request<Job>('POST', `${ws(id)}/jobs`, { body }),
    getJob: (id: WorkspaceId, jid: string) => request<Job>('GET', `${ws(id)}/jobs/${seg(jid)}`),
    /** pause / resume (paused or orphaned jobs) / cancel. */
    controlJob: (id: WorkspaceId, jid: string, control: JobControl) =>
      request<Job>('POST', `${ws(id)}/jobs/${seg(jid)}/${control}`, { body: {} }),
    /** Markdown text (`text/markdown`, or JSON `{markdown}`). */
    getJobReport: (id: WorkspaceId, jid: string) =>
      request<string>('GET', `${ws(id)}/jobs/${seg(jid)}/report`, { text: true }),

    // -- venues & budget -----------------------------------------------------------------------
    /** Profiles (names in `locale`, default: the workspace UI locale) + configured targets. */
    getVenues: (id: WorkspaceId, locale?: string) =>
      request<VenuesResponse>('GET', `${ws(id)}/venues`, { query: { locale } }),
    // -- own venue profiles (`id` is `venue/<slug>` or `tier/<slug>`) ------------------------
    getVenueProfile: (id: string, query: { workspace?: WorkspaceId; layer?: ProfileLayer; locale?: string } = {}) =>
      request<OwnProfileDetail>('GET', `/venues/profiles/${profilePath(id)}`, { query }),
    saveVenueProfile: (id: string, body: SaveProfileBody, locale?: string) =>
      request<OwnProfileDetail>('PUT', `/venues/profiles/${profilePath(id)}`, { body, query: { locale } }),
    deleteVenueProfile: (id: string, query: { layer: OwnProfileLayer; workspace?: WorkspaceId; force?: boolean }) =>
      request<unknown>('DELETE', `/venues/profiles/${profilePath(id)}`, { query }),
    exportVenueProfile: (id: string, query: { workspace?: WorkspaceId; layer?: ProfileLayer } = {}) =>
      request<{ filename: string; yaml: string }>('GET', `/venues/profiles/${profilePath(id)}/export`, { query }),
    draftVenueProfile: (body: DraftProfileBody) => request<ProfileDraft>('POST', '/venues/profiles/draft', { body }),
    importVenueProfile: (body: ImportProfileBody, locale?: string) =>
      request<OwnProfileDetail>('POST', '/venues/profiles/import', { body, query: { locale } }),
    getProfileFile: (layer: OwnProfileLayer, name: string, query: { workspace?: WorkspaceId; locale?: string } = {}) =>
      request<ProfileFile>('GET', `/venues/profile-files/${layer}/${seg(name)}`, { query }),
    saveProfileFile: (layer: OwnProfileLayer, name: string, body: { yaml: string; expected_revision?: string; replace?: boolean }, query: { workspace?: WorkspaceId; locale?: string } = {}) =>
      request<ProfileFile>('PUT', `/venues/profile-files/${layer}/${seg(name)}`, { body, query }),
    deleteProfileFile: (layer: OwnProfileLayer, name: string, query: { workspace?: WorkspaceId; force?: boolean } = {}) =>
      request<unknown>('DELETE', `/venues/profile-files/${layer}/${seg(name)}`, { query }),

    /** Ranking lists the user imported or downloaded (`~/.orange/venues/imports`; app-level), with the hosts each download contacts. */
    listRankLists: async (locale?: string): Promise<RankListsResponse> => {
      const body = await request<RankListsResponse | RankList[]>('GET', '/venues/imports', { query: { locale } });
      return Array.isArray(body)
        ? { items: body }
        : { items: body.items ?? [], downloads: body.downloads, official_pages: body.official_pages };
    },
    /** Import a CSV list (an upload as base64, or a path on the server's machine); warnings in `locale`. */
    importRankList: (body: ImportRankListRequest, locale?: string) =>
      request<RankImportResponse>('POST', '/venues/imports', { body, query: { locale } }),
    /**
     * Import the official CCF list from a PDF the user saved from the CCF site (base64; no path, no
     * file name). Same parser and stored result as `downloadRankList('ccf')`; www.ccf.org.cn is never
     * contacted. Allowed when literature access is off (then without new ISSNs).
     */
    importCcfFile: (contentBase64: string, workspace?: WorkspaceId, locale?: string) => {
      const body: ImportCcfFileRequest = { content_base64: contentBase64, ...(workspace ? { workspace } : {}) };
      return request<RankDownloadResponse>('POST', '/venues/imports/ccf', { body, query: { locale } });
    },
    removeRankList: (key: string, locale?: string) =>
      request<{ removed: RankList }>('DELETE', `/venues/imports/${seg(key)}`, { query: { locale } }),
    /** Offline lookup in the local lists by ISSN, name or short name. */
    lookupRanks: (q: string, systems?: string[], locale?: string) =>
      request<RankLookupResponse>('GET', '/venues/ranks', {
        query: { q, systems: systems && systems.length > 0 ? systems.join(',') : undefined, locale },
      }),
    /**
     * Explicit download of an open list on the server's machine: `ccf` or `doaj`; only the hosts
     * `listRankLists().downloads` names are contacted. Refused with 409 `venues.offline` for a workspace
     * whose literature access is off and in demo mode.
     */
    downloadRankList: (which: 'ccf' | 'doaj', workspace?: WorkspaceId, locale?: string) =>
      request<RankDownloadResponse>('POST', `/venues/downloads/${which}`, {
        body: workspace ? { workspace } : {},
        query: { locale },
      }),
    /** OpenAlex facts of a venue (only its name / ISSN is sent), its imported ranks and DOAJ entry. */
    getVenueFacts: (q: string, workspace?: WorkspaceId, locale?: string) =>
      request<VenueFactsResponse>('GET', '/venues/facts', { query: { q, workspace, locale } }),
    getBudget: (id: WorkspaceId) => request<BudgetSummary>('GET', `${ws(id)}/budget`),
    /** Cost baseline: P50 / P90 per point, verification and stage, and the verification target check. */
    getBudgetReport: (id: WorkspaceId, query: BudgetReportQuery = {}) =>
      request<BudgetReport>('GET', `${ws(id)}/budget/report`, { query: { job: query.job, since: query.since } }),
    /** "Add budget and continue": raise the project / one job's / one point's limit (a point raise resumes it). */
    raiseBudget: (id: WorkspaceId, body: RaiseBudgetRequest) =>
      request<RaiseBudgetResponse>('POST', `${ws(id)}/budget/raise`, { body }),

    // -- writing packages (orange paper pack) --------------------------------------------------
    /** Export a writing package; without `out` it goes to the workspace's `papers/packs/`. */
    exportPack: (id: WorkspaceId, body: PackRequest) => request<PackResult>('POST', `${ws(id)}/papers:pack`, { body }),
    /** Download URL of a zip package in `papers/packs/` (same-origin; the session cookie authenticates). */
    packDownloadUrl: (id: WorkspaceId, name: string) => buildUrl(baseUrl, `${ws(id)}/papers/packs/${seg(name)}`),

    // -- paper projects (orange paper …, docs/dev/WRITING.md) -----------------------------------
    /** Papers of the workspace; archived ones only with `all`. */
    listPapers: async (id: WorkspaceId, all = false) =>
      unwrapList(await request<ListResponse<Paper>>('GET', `${ws(id)}/papers`, { query: { all: all || undefined } })),
    /** New paper project from research points (`orange paper new`); returns the detail. */
    createPaper: (id: WorkspaceId, body: CreatePaperRequest) => request<PaperDetail>('POST', `${ws(id)}/papers`, { body }),
    getPaper: (id: WorkspaceId, pid: string) => request<PaperDetail>('GET', `${ws(id)}/papers/${seg(pid)}`),
    /** LaTeX templates; with `venue`: its official ones for papers in `language` come first. */
    listPaperTemplates: async (id: WorkspaceId, query: { venue?: string; language?: string } = {}) =>
      unwrapList(await request<ListResponse<PaperTemplate>>('GET', `${ws(id)}/papers:templates`, { query })),
    /** Say of which venues a template of the user's own folder is the official one. */
    setTemplateVenues: (id: WorkspaceId, template: string, venues: string[]) =>
      request<PaperTemplate>('PATCH', `${ws(id)}/papers:templates/${seg(template)}`, { body: { venues } }),
    /** Add a template as its publisher offers it, and build its sample (takes some seconds). */
    addPaperTemplate: (id: WorkspaceId, body: AddPaperTemplateRequest) =>
      request<PaperTemplateDetail>('POST', `${ws(id)}/papers:templates`, { body }),
    /** A template and what Orange found in it. */
    getPaperTemplate: (id: WorkspaceId, template: string) =>
      request<PaperTemplateDetail>('GET', `${ws(id)}/papers:templates/${seg(template)}`),
    /** Build the sample of one of the user's own templates again. */
    tryPaperTemplate: (id: WorkspaceId, template: string) =>
      request<PaperTemplateDetail>('POST', `${ws(id)}/papers:templates/${seg(template)}/trial`),
    /** Delete one of the user's own templates; the papers of this project that used it. */
    deletePaperTemplate: (id: WorkspaceId, template: string) =>
      request<{ papers: string[] }>('DELETE', `${ws(id)}/papers:templates/${seg(template)}`),
    /** URL of the sample PDF (same origin, inline). */
    paperTemplateSampleUrl: (id: WorkspaceId, template: string) => buildUrl(baseUrl, `${ws(id)}/papers:templates/${seg(template)}/sample`, {}),
    /** Venue, template and page limit of a paper; only these lines of paper.toml change. */
    setPaperFormat: (id: WorkspaceId, pid: string, body: PaperFormatRequest) =>
      request<PaperDetail>('PUT', `${ws(id)}/papers/${seg(pid)}/format`, { body }),
    /** The user accepts an open gate about the author names, with a reason. */
    acceptPaperFormat: (id: WorkspaceId, pid: string, body: AcceptPaperFormatRequest) =>
      request<PaperDetail>('POST', `${ws(id)}/papers/${seg(pid)}/format/accept`, { body }),
    /** A user status action (confirm the outline, mark ready to submit, reopen, cancel, resume, archive, restore). */
    markPaper: (id: WorkspaceId, pid: string, body: MarkPaperRequest) =>
      request<PaperDetail>('POST', `${ws(id)}/papers/${seg(pid)}/mark`, { body }),
    /** Failing gates of the submittable state (empty: it may be marked ready to submit). Read-only. */
    getPaperGates: async (id: WorkspaceId, pid: string) =>
      unwrapList(await request<ListResponse<PaperGate>>('GET', `${ws(id)}/papers/${seg(pid)}/gates`)),
    /** Synchronous safe build (up to its time limit); a failing build is `ok: false`, not an error. */
    buildPaper: (id: WorkspaceId, pid: string, engine: 'auto' | 'texlive' | 'docker' | 'tectonic' = 'auto') =>
      request<BuildResultResponse>('POST', `${ws(id)}/papers/${seg(pid)}/build`, { body: { engine } }),
    /** One-way Word export; a gate or pandoc failure is `ok: false`, not an HTTP error. */
    exportPaperWord: (id: WorkspaceId, pid: string, body: ExportPaperWordRequest = {}) =>
      request<PaperWordResult>('POST', `${ws(id)}/papers/${seg(pid)}/word`, { body }),
    /** The last Word report (404 when this paper has none). */
    getPaperWordReport: (id: WorkspaceId, pid: string) => request<PaperWordResult>('GET', `${ws(id)}/papers/${seg(pid)}/word`),
    /** Same-origin download URL of the DOCX whose hash the last successful export recorded. */
    paperWordUrl: (id: WorkspaceId, pid: string) => buildUrl(baseUrl, `${ws(id)}/papers/${seg(pid)}/word/file`),
    /** The end of the TeX log of the last build (`log: null` when TeX did not run). */
    getPaperBuildLog: (id: WorkspaceId, pid: string) => request<BuildLog>('GET', `${ws(id)}/papers/${seg(pid)}/build/log`),
    /** Numbers of the body that do not come from the ledger, with file, line and column. */
    lintPaperNumbers: (id: WorkspaceId, pid: string) =>
      request<LintReport>('POST', `${ws(id)}/papers/${seg(pid)}/lint-numbers`, { body: {} }),
    /** The citation gate (also writes library.bib with the cited verified entries). */
    citeCheckPaper: (id: WorkspaceId, pid: string, opts?: { recheckRetractions?: boolean }) =>
      request<CiteReport>('POST', `${ws(id)}/papers/${seg(pid)}/cite-check`, {
        body: opts?.recheckRetractions === false ? { recheck_retractions: false } : {},
      }),
    listPaperSections: async (id: WorkspaceId, pid: string) =>
      unwrapList(await request<ListResponse<PaperSection>>('GET', `${ws(id)}/papers/${seg(pid)}/sections`)),
    /** LaTeX source of one section (read-only). */
    getPaperSection: (id: WorkspaceId, pid: string, name: string) =>
      request<PaperSectionSource>('GET', `${ws(id)}/papers/${seg(pid)}/sections/${seg(name)}`),
    /** AI-use ledger and the statement the next build typesets. */
    getPaperAiUse: (id: WorkspaceId, pid: string) => request<AiUseView>('GET', `${ws(id)}/papers/${seg(pid)}/ai-use`),
    /** Start the writing job (outline → your confirmation → sections → build); 202 with the job. */
    startPaperWriting: (id: WorkspaceId, pid: string, body: WritePaperRequest = {}) =>
      request<Job>('POST', `${ws(id)}/papers/${seg(pid)}/write`, { body }),
    getPaperOutline: (id: WorkspaceId, pid: string) => request<OutlineView>('GET', `${ws(id)}/papers/${seg(pid)}/outline`),
    /** The user's own edit of outline.md before confirming it; `sha256` is the one of the text it was based on (stale → 409 `conflict`). */
    savePaperOutline: (id: WorkspaceId, pid: string, body: SaveOutlineRequest) =>
      request<OutlineView>('PUT', `${ws(id)}/papers/${seg(pid)}/outline`, { body }),
    /** Confirm the outline or ask for changes (answers the writing job's blocking question). */
    paperOutlineAction: (id: WorkspaceId, pid: string, body: OutlineActionRequest) =>
      request<OutlineView>('POST', `${ws(id)}/papers/${seg(pid)}/outline`, { body }),
    /** Verified works the writing job proposes for missing citations; with `all` also decided ones. */
    listReferenceProposals: async (id: WorkspaceId, pid: string, all = false) =>
      unwrapList(
        await request<ListResponse<ReferenceProposal>>('GET', `${ws(id)}/papers/${seg(pid)}/references`, {
          query: { all: all || undefined },
        }),
      ),
    /** Add candidate `candidate` (1-based) of a proposal to the library; a later revision may cite it. */
    acceptReference: (id: WorkspaceId, pid: string, rid: string, candidate = 1) =>
      request<{ proposal: string; citekey: string; key: string; citable: boolean }>(
        'POST',
        `${ws(id)}/papers/${seg(pid)}/references/${seg(rid)}/accept`,
        { body: { candidate } },
      ),
    // --- reference library (docs/dev/REFERENCES.md) ---------------------------------------
    listReferences: (id: WorkspaceId, status: ReferenceStatusFilter = 'all') =>
      request<ReferenceList>('GET', `${ws(id)}/references`, { query: { status: status === 'all' ? undefined : status } }),
    getReference: (id: WorkspaceId, citekey: string) => request<ReferenceEntry>('GET', `${ws(id)}/references/${seg(citekey)}`),
    /** Add a known work with verification; 422 `references.not_verified` unless `allow_unverified`. */
    addReference: (id: WorkspaceId, body: AddReferenceRequest) =>
      request<AddReferenceResult>('POST', `${ws(id)}/references`, { body }),
    /** Bring the (verified) works the points name into the library. */
    referencesFromPoints: async (id: WorkspaceId, points: string[], keys?: string[]) =>
      unwrapList(
        await request<ListResponse<FromPointsItem>>('POST', `${ws(id)}/references:from-points`, {
          body: keys && keys.length > 0 ? { points, keys } : { points },
        }),
      ),
    checkRetractions: (id: WorkspaceId, body: CheckRetractionsRequest = {}) =>
      request<RetractionReport>('POST', `${ws(id)}/references:check-retractions`, { body }),
    /** Parse and preview an exported reference list (no write, no network; works read-only). */
    previewReferenceImport: (id: WorkspaceId, content_base64: string) =>
      request<ReferenceImportPreview>('POST', `${ws(id)}/references:import-preview`, {
        body: { content_base64 },
      }),
    /** Import chosen entries from an exported reference list as unverified entries. */
    importReferences: (id: WorkspaceId, body: ImportReferencesRequest) =>
      request<ReferenceImportResult>('POST', `${ws(id)}/references:import`, { body }),
    /** Verify existing unverified entries against the enabled literature services (at most 100). */
    verifyReferences: (id: WorkspaceId, citekeys: string[]) =>
      request<VerifyReferencesResult>('POST', `${ws(id)}/references:verify`, { body: { citekeys } }),
    confirmReference: (id: WorkspaceId, citekey: string, note: string, revision?: number) =>
      request<ReferenceEntry>('POST', `${ws(id)}/references/${seg(citekey)}/confirm`, {
        body: revision === undefined ? { note } : { note, revision },
      }),
    removeReference: (id: WorkspaceId, citekey: string, revision?: number) =>
      request<void>('DELETE', `${ws(id)}/references/${seg(citekey)}`, { query: { revision } }),
    /** Download the open-access full text (arXiv LaTeX source, else a PDF); may take a minute. */
    fetchFulltext: (id: WorkspaceId, citekey: string, body: FetchFulltextRequest = {}) =>
      request<{ entry: ReferenceEntry; fulltext: ReferenceFulltext }>('POST', `${ws(id)}/references/${seg(citekey)}/fulltext`, {
        body,
      }),
    readFulltext: (id: WorkspaceId, citekey: string) =>
      request<FulltextText>('GET', `${ws(id)}/references/${seg(citekey)}/fulltext`),
    dismissReference: (id: WorkspaceId, pid: string, rid: string) =>
      request<{ proposal: string; status: string }>('POST', `${ws(id)}/papers/${seg(pid)}/references/${seg(rid)}/dismiss`, {
        body: {},
      }),
    /** Start the pre-submission self-check (review rounds with revision); 202 with the job. */
    startPaperReview: (id: WorkspaceId, pid: string, body: ReviewPaperRequest = {}) =>
      request<Job>('POST', `${ws(id)}/papers/${seg(pid)}/review`, { body }),
    listPaperReviews: (id: WorkspaceId, pid: string) =>
      request<ReviewRoundsResponse>('GET', `${ws(id)}/papers/${seg(pid)}/reviews`),
    getPaperReview: (id: WorkspaceId, pid: string, round: number | 'latest') =>
      request<ReviewRoundDetail>('GET', `${ws(id)}/papers/${seg(pid)}/reviews/${seg(String(round))}`),
    /** Accept the open blockers of the latest round (all, or `items`), or waive the self-check before any round. */
    acceptPaperReview: (id: WorkspaceId, pid: string, body: AcceptReviewRequest) =>
      request<PaperDetail & { gates: PaperGate[] }>('POST', `${ws(id)}/papers/${seg(pid)}/review/accept`, { body }),
    /** Current citation-support report, Markdown, fresh item ids and call estimate (read-only). */
    getPaperCiteSupport: (id: WorkspaceId, pid: string, opts?: { refresh?: boolean }) =>
      request<CiteSupportView>('GET', `${ws(id)}/papers/${seg(pid)}/cite-support`, {
        query: opts?.refresh ? { refresh: 'true' } : undefined,
      }),
    /** Start the citation support check job; 202 with the job. */
    startPaperCiteSupport: (id: WorkspaceId, pid: string, body: CiteSupportPaperRequest = {}) =>
      request<Job>('POST', `${ws(id)}/papers/${seg(pid)}/cite-support`, { body }),
    /** URL of the PDF of the last successful build (same-origin link). `inline` serves it for the
     * browser's own PDF viewer (a same-origin iframe); `v` busts the cache after a rebuild. */
    paperPdfUrl: (id: WorkspaceId, pid: string, opts?: { inline?: boolean; v?: string }) =>
      buildUrl(baseUrl, `${ws(id)}/papers/${seg(pid)}/pdf`, {
        inline: opts?.inline ? 'true' : undefined,
        v: opts?.v,
      }),
    /** The paper's ledger values, read-only (nothing written, no event), with the keys the body uses. */
    getPaperValues: async (id: WorkspaceId, pid: string): Promise<PaperValuesView> =>
      normalizePaperValuesView(await request<PaperValuesView>('GET', `${ws(id)}/papers/${seg(pid)}/values`)),
    /** Regenerate `orange-values.tex` / `values.json` (the POST; writes when they changed). */
    writePaperValues: (id: WorkspaceId, pid: string) =>
      request<Omit<PaperValuesView, 'keys_used' | 'unknown_keys' | 'keys_error'>>(
        'POST',
        `${ws(id)}/papers/${seg(pid)}/values`,
        { body: {} },
      ),
    /** Preflight of an external review: reviewer models, whether remote needs confirmation, the warning. */
    getExternalReviewPlan: (id: WorkspaceId) =>
      request<ExternalReviewPlan>('GET', `${ws(id)}/papers:review-external`),
    /** Review someone else's manuscript (a path or an upload); runs for minutes: no client timeout. */
    reviewExternal: (id: WorkspaceId, body: ExternalReviewRequest) =>
      request<ExternalReviewResult>('POST', `${ws(id)}/papers:review-external`, { body }),

    // -- models, providers, APIs ---------------------------------------------------------------
    listModels: async () => unwrapList(await request<ListResponse<ModelInfo>>('GET', '/models')),
    /** Effective routing; with `workspace` the project scope is included. */
    getRouting: (workspace?: WorkspaceId) =>
      request<ModelRouting>('GET', '/models/routing', { query: { workspace } }),
    putRouting: (body: PutRoutingRequest) => request<ModelRouting>('PUT', '/models/routing', { body }),
    listProviders: async () => unwrapList(await request<ListResponse<ProviderInfo>>('GET', '/providers')),
    addProvider: (body: AddProviderRequest) => request<ProviderInfo>('POST', '/providers', { body }),
    editProvider: (pid: string, body: EditProviderRequest) =>
      request<ProviderInfo>('PATCH', `/providers/${seg(pid)}`, { body }),
    removeProvider: (pid: string) => request<void>('DELETE', `/providers/${seg(pid)}`),
    getProviderUsage: (pid: string, workspace?: WorkspaceId) =>
      request<ProviderUsage>('GET', `/providers/${seg(pid)}/usage`, { query: { workspace } }),
    getProviderModels: (pid: string, refresh = false) =>
      request<ProviderModels>('GET', `/providers/${seg(pid)}/models`, { query: { refresh } }),
    /** Set or replace the API key of an existing provider (incl. built-in presets). */
    setProviderKey: (pid: string, body: SetProviderKeyRequest) =>
      request<ProviderInfo>('PUT', `/providers/${seg(pid)}/key`, { body }),
    testProvider: (pid: string, body: TestProviderRequest = {}) =>
      request<ConnectionTestResult>('POST', `/providers/${seg(pid)}/test`, { body }),
    /** Set or clear "I run this model server myself" (needs the provider's own base_url). */
    setProviderSelfHosted: (pid: string, selfHosted: boolean) =>
      request<ProviderInfo>('PUT', `/providers/${seg(pid)}/self_hosted`, { body: { self_hosted: selfHosted } }),
    /** Record or clear your zero-data-retention statement for a provider account (`[privacy] zdr_only`). */
    setProviderZeroDataRetention: (pid: string, zdr: boolean) =>
      request<ProviderInfo>('PUT', `/providers/${seg(pid)}/zero_data_retention`, { body: { zero_data_retention: zdr } }),
    listApis: async () => unwrapList(await request<ListResponse<ApiInfo>>('GET', '/apis')),
    saveApi: (body: SaveApiRequest) => request<ApiInfo>('POST', '/apis', { body }),
    testApi: (aid: string) => request<ConnectionTestResult>('POST', `/apis/${seg(aid)}/test`, { body: {} }),

    // -- privacy & permissions (plan §5.18, D1′) ------------------------------------------------
    /** Everything that can contact something outside this computer; with `workspace` the project's modes apply. */
    getDataFlow: (workspace?: WorkspaceId) => request<DataFlowReport>('GET', '/privacy/dataflow', { query: { workspace } }),
    /** Local crash reports (recorded only when `[telemetry] crash_reports` is on; never sent). */
    listCrashReports: () => request<CrashReportList>('GET', '/crash-reports'),
    getCrashReport: (rid: string) => request<CrashReport>('GET', `/crash-reports/${seg(rid)}`),
    clearCrashReports: () => request<{ removed: number }>('DELETE', '/crash-reports'),
    /** The chat agent's permission settings, the effective policy and each tool's decision. */
    getPermissions: (workspace?: WorkspaceId) => request<PermissionsReport>('GET', '/permissions', { query: { workspace } }),

    // -- compute servers (orange compute …) -----------------------------------------------------
    /** `local` first, then the configured servers; with `workspace` the project default is marked. */
    listComputeBackends: (workspace?: WorkspaceId) =>
      request<ComputeBackendsResponse>('GET', '/compute/backends', { query: { workspace } }),
    saveComputeBackend: (id: string, body: SaveComputeBackendRequest) =>
      request<ComputeBackend>('PUT', `/compute/backends/${seg(id)}`, { body }),
    removeComputeBackend: (id: string) => request<void>('DELETE', `/compute/backends/${seg(id)}`),
    /** SSH / local connection check (30 s with the defaults: connect timeout per machine incl. jump hosts + 20 s; at most 620 s); failures are `ok: false`, not errors. */
    testComputeBackend: (id: string) =>
      request<ComputeCheckReport>('POST', `/compute/backends/${seg(id)}/test`, { body: {} }),

    // -- runs (imported results; orange run …) --------------------------------------------------
    listRuns: async (id: WorkspaceId, query: RunListQuery = {}) =>
      unwrapList(
        await request<ListResponse<RunSummary>>('GET', `${ws(id)}/runs`, {
          query: { experiment: query.experiment, point: query.point, mark: query.mark },
        }),
      ),
    /** One run with its record, ledger entries and `data_manifest` (the run's data against `data/MANIFEST.sha256`). */
    getRun: async (id: WorkspaceId, rid: string): Promise<RunDetail> =>
      normalizeRunDetail(await request<RunDetail>('GET', `${ws(id)}/runs/${seg(rid)}`)),
    /** Experiments of the workspace (id, title, point, run count). */
    listExperiments: async (id: WorkspaceId) =>
      unwrapList(await request<ListResponse<Experiment>>('GET', `${ws(id)}/experiments`)),
    /** Mark a run for_paper / void / none (void needs a reason and is final); a stale `revision` → 409 `conflict`. */
    markRun: (id: WorkspaceId, rid: string, body: MarkRunRequest) =>
      request<RunSummary>('POST', `${ws(id)}/runs/${seg(rid)}/mark`, { body }),
    /** Import a folder of results computed elsewhere (may take long: no client timeout). */
    importRun: (id: WorkspaceId, body: ImportRunRequest) =>
      request<ImportRunResult>('POST', `${ws(id)}/runs:import`, { body }),
    /** Metric curves of a run's own metrics.jsonl (read-only); `metrics` filters (default all). */
    getRunCurves: async (id: WorkspaceId, rid: string, metrics?: string[]): Promise<RunCurves> =>
      normalizeRunCurves(
        await request<RunCurves>('GET', `${ws(id)}/runs/${seg(rid)}/curves`, {
          query: metrics && metrics.length > 0 ? { metric: metrics } : undefined,
        }),
      ),
    /** The workspace's evidence ledger, oldest first, with filters and pagination. */
    listLedger: async (id: WorkspaceId, query: LedgerQuery = {}): Promise<LedgerResponse> =>
      normalizeLedgerResponse(
        await request<LedgerResponse>('GET', `${ws(id)}/ledger`, {
          query: {
            experiment: query.experiment,
            point: query.point,
            run: query.run,
            metric: query.metric,
            citable: query.citable,
            mark: query.mark,
            limit: query.limit,
            offset: query.offset,
          },
        }),
      ),

    // -- datasets (orange data …, docs/dev/COMPUTE.md §11) ----------------------------------------
    /** Registered datasets with their file status, the manifest status and the runs that recorded other data. */
    listDatasets: async (id: WorkspaceId): Promise<DatasetsResponse> => {
      const body = await request<Partial<DatasetsResponse>>('GET', `${ws(id)}/datasets`);
      return { items: body?.items ?? [], manifest: body?.manifest ?? null, runs_data_differs: body?.runs_data_differs ?? [] };
    },
    getDataset: (id: WorkspaceId, did: string) => request<Dataset>('GET', `${ws(id)}/datasets/${seg(did)}`),
    /** Copy a file or folder of the server's machine into `data/raw/` or `data/processed/` (may take long: no timeout). */
    importDataset: (id: WorkspaceId, body: ImportDatasetRequest) =>
      request<DatasetOutcome>('POST', `${ws(id)}/datasets:import`, { body }),
    /** Register files already under `data/raw/` or `data/processed/` (workspace-relative path). */
    registerDataset: (id: WorkspaceId, body: RegisterDatasetRequest) =>
      request<DatasetOutcome>('POST', `${ws(id)}/datasets`, { body }),
    /** Edit the description of a dataset; a stale `revision` → 409 `conflict`. */
    updateDataset: (id: WorkspaceId, did: string, body: UpdateDatasetRequest) =>
      request<Dataset>('PATCH', `${ws(id)}/datasets/${seg(did)}`, { body }),
    /** Hash the dataset's files again (after a change under `data/processed/`). */
    rehashDataset: (id: WorkspaceId, did: string) =>
      request<DatasetRehashResult>('POST', `${ws(id)}/datasets/${seg(did)}/rehash`, { body: {} }),
    /** Unregister a dataset; its files stay where they are. */
    removeDataset: (id: WorkspaceId, did: string) => request<void>('DELETE', `${ws(id)}/datasets/${seg(did)}`),
    getDataManifest: (id: WorkspaceId) => request<DataManifestStatus>('GET', `${ws(id)}/data/manifest`),
    /** Write `data/MANIFEST.sha256` and `data/DATASHEET.md` again (hashes changed files). */
    refreshDataManifest: (id: WorkspaceId) => request<DataManifestStatus>('POST', `${ws(id)}/data/manifest`, { body: {} }),
    /** Hash the data files never checked on this computer (no manifest rewrite); can take long. */
    checkDataFiles: (id: WorkspaceId) => request<DataManifestStatus>('POST', `${ws(id)}/data/manifest:check`, { body: {} }),

    // -- figures and tables from the ledger (orange figure / table …) -----------------------------
    listFigures: async (id: WorkspaceId) => unwrapList(await request<ListResponse<FigureInfo>>('GET', `${ws(id)}/figures`)),
    /** A figure with its provenance and, for an Orange chart, the plotted data. */
    getFigure: (id: WorkspaceId, name: string) => request<FigureInfo>('GET', `${ws(id)}/figures/${seg(name)}`),
    /** `<img src>` of a figure the browser can show (`preview: true`; same-origin, sandboxed). */
    figurePreviewUrl: (id: WorkspaceId, name: string) => buildUrl(baseUrl, `${ws(id)}/figures/${seg(name)}/preview`),
    /** Record the provenance of an image in `results/figures/` made elsewhere. */
    registerFigure: (id: WorkspaceId, name: string, body: RegisterFigureRequest) =>
      request<FigureInfo>('POST', `${ws(id)}/figures/${seg(name)}/provenance`, { body }),
    /** Draw a chart from the ledger into `results/figures/<name>.pdf` (+ SVG preview and provenance). */
    createChart: (id: WorkspaceId, body: ChartRequest) => request<FigureInfo>('POST', `${ws(id)}/charts`, { body }),
    /** Draw an Orange chart again from the values it shows, `width_mm` wide (absent: as wide as it is). */
    redrawChart: (id: WorkspaceId, name: string, body: { width_mm?: number } = {}) =>
      request<FigureInfo>('POST', `${ws(id)}/figures/${seg(name)}/redraw`, { body }),
    listTables: async (id: WorkspaceId) => unwrapList(await request<ListResponse<TableInfo>>('GET', `${ws(id)}/tables`)),
    /** A table with its LaTeX source, CSV and provenance. */
    getTable: (id: WorkspaceId, name: string) => request<TableInfo>('GET', `${ws(id)}/tables/${seg(name)}`),
    /** Generate `results/tables/<name>.tex` (+ CSV); with `paper` also the paper's copy. */
    createTable: (id: WorkspaceId, body: TableRequest) => request<TableInfo>('POST', `${ws(id)}/tables`, { body }),

    // -- reproduction packages (orange repro export) ----------------------------------------------
    /** Export a reproduction package for a paper or chosen runs; without `out` it goes to `results/repro/`. */
    exportRepro: (id: WorkspaceId, body: ReproRequest) => request<ReproResult>('POST', `${ws(id)}/repro`, { body }),
    /** Download URL of a zip package in `results/repro/` (same-origin; the session cookie authenticates). */
    reproDownloadUrl: (id: WorkspaceId, name: string) => buildUrl(baseUrl, `${ws(id)}/repro/${seg(name)}`),

    // -- chat attachments (the conversation's own knowledge layer) -----------------------------
    /** Files attached to one conversation (`thread` = the AG-UI `threadId`), with the server's limits. */
    listChatAttachments: (id: WorkspaceId, thread: string) =>
      request<ChatAttachmentsResponse>('GET', `${ws(id)}/chat/${seg(thread)}/attachments`),
    /** Attach a Markdown / text / PDF file; indexed in the background for that conversation's agent. */
    attachChatFile: (id: WorkspaceId, thread: string, body: AttachChatFileRequest) =>
      request<ChatAttachment & { indexing?: boolean }>('POST', `${ws(id)}/chat/${seg(thread)}/attachments`, { body }),
    removeChatAttachment: (id: WorkspaceId, thread: string, name: string) =>
      request<void>('DELETE', `${ws(id)}/chat/${seg(thread)}/attachments/${seg(name)}`),
    /** End the conversation's knowledge: every attached file and its index are deleted. */
    dropChatAttachments: (id: WorkspaceId, thread: string) =>
      request<void>('DELETE', `${ws(id)}/chat/${seg(thread)}/attachments`),

    // -- chat conversations (the server-held history; reopen after a reload) -------------------
    /** The workspace's conversations, newest first. */
    listConversations: async (id: WorkspaceId, limit = 50) =>
      unwrapList(await request<ListResponse<ConversationSummary>>('GET', `${ws(id)}/conversations`, { query: { limit } })),
    /** One conversation as the client holds it: messages, pending questions and approval interrupts. */
    getConversation: (id: WorkspaceId, cid: string) =>
      request<ConversationView>('GET', `${ws(id)}/conversations/${seg(cid)}`),
    renameConversation: (id: WorkspaceId, cid: string, body: RenameConversationRequest) =>
      request<ConversationSummary>('PATCH', `${ws(id)}/conversations/${seg(cid)}`, { body }),
    /** Delete the conversation and its attached files; refused (409) while it is still answering. */
    deleteConversation: (id: WorkspaceId, cid: string) =>
      request<void>('DELETE', `${ws(id)}/conversations/${seg(cid)}`),

    // -- skills (layers, builtin overrides, update diffs, script consent) ----------------------
    /** Effective skills (nearest layer wins); with `workspace` the project layer is included. */
    listSkills: (workspace?: WorkspaceId) => request<SkillsResponse>('GET', '/skills', { query: { workspace } }),
    /** The builtin copies whose builtin changed or was removed (hashes only). */
    listSkillOverrides: async (workspace?: WorkspaceId) =>
      unwrapList(await request<ListResponse<BuiltinOverrideStatus>>('GET', '/skills/overrides', { query: { workspace } })),
    /** Copy builtin `name` into a writable layer, where it shadows the builtin. */
    overrideSkill: (name: string, body: OverrideSkillRequest) =>
      request<SkillInfo>('POST', `/skills/${seg(name)}/override`, { body }),
    /** The copy→builtin diff and the builtin-as-copied→builtin diff (untrusted text). */
    skillDiff: (name: string, scope?: SkillScope, workspace?: WorkspaceId) =>
      request<BuiltinUpdateDiff>('GET', `/skills/${seg(name)}/diff`, { query: { scope, workspace } }),
    /** Keep my copy: re-point its source at the builtin shipped now (the copy's files stay). */
    keepSkill: (name: string, body: KeepSkillRequest) =>
      request<BuiltinUpdateDiff>('POST', `/skills/${seg(name)}/keep`, { body }),
    /** The skill's script files, strict tree hash and consent status. */
    skillScripts: (name: string, scope?: SkillScope, workspace?: WorkspaceId) =>
      request<SkillScripts>('GET', `/skills/${seg(name)}/scripts`, { query: { scope, workspace } }),
    /** Record script consent (bound to `expected_sha256`); nothing is executed. */
    confirmSkillScripts: (name: string, body: ConfirmScriptsRequest) =>
      request<SkillInfo>('POST', `/skills/${seg(name)}/confirm`, { body }),
    /** Withdraw the script confirmation (`{revoked}`). */
    revokeSkillScripts: (name: string, scope?: SkillScope, workspace?: WorkspaceId) =>
      request<{ revoked: boolean }>('DELETE', `/skills/${seg(name)}/confirm`, { query: { scope, workspace } }),

    // -- URLs for non-JSON transports (SSE: see sse.ts) ----------------------------------------
    /** AG-UI endpoint for `@ag-ui/client` `HttpAgent`. */
    chatUrl: (id: WorkspaceId) => buildUrl(baseUrl, `${ws(id)}/chat`),
  };
}

export type OrangeClient = ReturnType<typeof createClient>;
