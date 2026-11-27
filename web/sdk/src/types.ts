/**
 * Orange REST + SSE API types (ARCHITECTURE.md §7).
 *
 * Hand-written against the contract while the server is being built. This is the ONLY module with
 * API types: when the server's OpenAPI schema is available it will be replaced by types generated
 * with `openapi-typescript` (keep the exported names as aliases over the generated `components`).
 *
 * Enum values are stable English keys (plan §5.13); labels come from `content/locales`.
 */

// ---------------------------------------------------------------------------------------------
// Shared primitives
// ---------------------------------------------------------------------------------------------

/** ISO-8601 timestamp in UTC, e.g. `2026-11-27T12:00:00Z`. */
export type Timestamp = string;

/** Workspace id (UUID from the workspace registry). */
export type WorkspaceId = string;

/** List responses: `{ items: [...] }`. The client also tolerates a bare JSON array. */
export interface ListResponse<T> {
  items: T[];
  /** Total before paging, when the server pages. */
  total?: number;
}

/** Error envelope of every non-2xx JSON response. */
export interface ErrorEnvelope {
  error: {
    /** Stable code, e.g. `conflict`, `point.invalid_transition`; UI message key is `errors.<code>`. */
    code: string;
    message: string;
    details?: Record<string, unknown>;
  };
}

export interface VersionInfo {
  name: string;
  version: string;
  api_version: number;
  min_client_version?: string | null;
}

/** Supported interface locales. */
export type UiLocale = 'en' | 'zh-CN';

// ---------------------------------------------------------------------------------------------
// Workspaces
// ---------------------------------------------------------------------------------------------

export interface WorkspaceRef {
  id: WorkspaceId;
  name: string;
  path: string;
  ui_locale?: UiLocale | null;
  /** The registered folder no longer exists. */
  missing?: boolean;
  /** Written by a newer Orange: open read-only (plan §5.19). */
  read_only?: boolean;
  last_opened_at?: Timestamp | null;
}

export interface OpenWorkspaceRequest {
  path: string;
  init: boolean;
  name?: string;
  locale?: UiLocale;
}

/** GET /workspaces/{ws} */
export interface WorkspaceSummary extends WorkspaceRef {
  agent_language?: string | null;
  /** Number of points per status (archived included). Missing statuses count as 0. */
  counts_by_status: Partial<Record<PointStatus, number>>;
  open_questions: number;
  blocking_questions?: number;
  running_jobs: Job[];
  budget: BudgetSummary;
  last_seq?: number;
}

// ---------------------------------------------------------------------------------------------
// Research points (plan §5.2, §5.3, §5.4)
// ---------------------------------------------------------------------------------------------

export const POINT_STATUSES = [
  'candidate',
  'unverified',
  'queued',
  'verifying',
  'verified',
  'inconclusive',
  'below_bar',
  'rejected',
  'selected',
  'in_progress',
  'completed',
  'archived',
] as const;
export type PointStatus = (typeof POINT_STATUSES)[number];

export const POINT_STAGES = ['planning', 'experimenting', 'analyzing', 'writing', 'reviewing'] as const;
export type PointStage = (typeof POINT_STAGES)[number];

export type PointOrigin = 'agent' | 'user';
export type EvidenceType = 'experiment' | 'reasoning';
export type ConclusionValue = 'recommend' | 'doable_with_gaps' | 'not_recommended';

/** The six 0–5 dimensions; the 7th (R, rigor) is a checklist (see {@link Rigor}). */
export const SCORE_DIMENSIONS = ['N', 'S', 'F', 'V', 'C', 'E'] as const;
export type ScoreDimension = (typeof SCORE_DIMENSIONS)[number];

export const RIGOR_ITEMS = [
  'preregistered_metric',
  'fair_baseline',
  'no_leakage',
  'sealed_evaluator',
  'no_post_hoc_metric_swap',
] as const;
export type RigorItem = (typeof RIGOR_ITEMS)[number];

export const POINT_ACTIONS = ['verify', 'select', 'archive', 'restore', 'pin', 'unpin', 'pause', 'resume'] as const;
export type PointAction = (typeof POINT_ACTIONS)[number];

export const DIFFERENCE_AXES = ['problem', 'method', 'data', 'finding'] as const;
export type DifferenceAxis = (typeof DIFFERENCE_AXES)[number];

export interface ClosestWork {
  /** Canonical key from a real literature lookup: `doi:<doi>`, `arxiv:<id>`, `openalex:<W-id>`, `dblp:<key>`. */
  key: string;
  title: string;
  year?: number | null;
  venue?: string | null;
  url?: string | null;
  /** Identifier resolved against a literature source (only verified works may be cited). */
  verified: boolean;
  differences: Partial<Record<DifferenceAxis, string | null>>;
}

export type ValidationKind = 'experiment' | 'reasoning' | 'undecided';

export interface Validation {
  kind: ValidationKind;
  mve_plan?: string | null;
  success_threshold?: string | null;
  kill_criteria?: string | null;
  /** For reasoning-verified points: the minimal experiment that would upgrade the evidence. */
  upgrade_experiment?: string | null;
}

export interface JudgeScore {
  /** Exact model snapshot id, `provider:model`. */
  model: string;
  family: string;
  value: number;
  rationale?: string | null;
}

export interface DimensionScore {
  /** Mean over judges, 0–5. `null` = not scored yet (e.g. E before verification). */
  value: number | null;
  evidence: string[];
  judges: JudgeScore[];
  /** Spread between judges, max − min (shown as ±). */
  disagreement?: number | null;
  /** Judges disagree by more than 1 point (plan §5.3). */
  needs_human_review?: boolean;
}

export type Rigor = Record<RigorItem, boolean | null>;

export type VenueLevel = 'meets' | 'borderline' | 'below' | 'out_of_scope';
export type Confidence = 'low' | 'medium' | 'high';

/** Core `VenueVerdict` (orange_core/shared_types.py). Never a probability. */
export interface VenueFit {
  target_id: string;
  profile_version?: string | null;
  level: VenueLevel;
  /** What is still missing to reach this target. */
  gaps: string[];
  confidence: Confidence;
  /** Spread between judges (0 = unanimous). */
  disagreement?: number | null;
  /** The judgement record. */
  rationale?: string | null;
  /** 0–1. */
  scope_match?: number | null;
  judges?: string[];
  assessed_at?: Timestamp | null;
  rubric_version?: string | null;
}

/** Core `PointFlags`; `needs_input` is derived server-side from `open_blocking_questions`. */
export interface PointFlags {
  needs_input: boolean;
  paused: boolean;
  failed: boolean;
  stale: boolean;
  open_blocking_questions?: string[];
  /** Codes (`points.stale_reason.<code>`) or free text. */
  stale_reasons?: string[];
}

/**
 * Core `CardConclusion` (plan §5.3.1): verdict + reason + next step. `reason_key` / `next_step_key`
 * are full message keys (`points.reason.*`, `points.next_step.*`) formatted with `args`; `note` is
 * optional free text from an agent.
 */
export interface CardConclusion {
  value: ConclusionValue;
  reason_key: string;
  next_step_key: string;
  args: Record<string, string | number>;
  note?: string | null;
}
/** @deprecated alias kept for readability; same as {@link CardConclusion}. */
export type Conclusion = CardConclusion;

/** Core `Resources`. */
export interface Resources {
  datasets: string[];
  /** Free-text compute estimate, e.g. "1 GPU-hour (A100)". */
  compute: string;
  /** Estimated total verification cost in CNY. */
  est_cost_cny: number | null;
}

/** Core `Transition` (one history entry). */
export interface HistoryEntry {
  from: PointStatus | null;
  to: PointStatus | null;
  /** Core action id (`points.action.<id>`): create, enqueue, request_verify, start_verify, … */
  action: string;
  actor: EventActor;
  reason?: string | null;
  ts: Timestamp;
  stage?: PointStage | null;
  seq?: number | null;
}

export interface ResearchPoint {
  /** `P0001` */
  id: string;
  slug: string;
  origin: PointOrigin;
  title: string;
  problem?: string | null;
  hypothesis?: string | null;
  motivation?: string | null;
  closest_work: ClosestWork[];
  claimed_delta?: string | null;
  method?: string | null;
  validation: Validation;
  resources: Resources;
  risks: string[];
  scores: Partial<Record<ScoreDimension, DimensionScore>>;
  rigor: Partial<Rigor>;
  rubric_version?: string | null;
  venue_fit: VenueFit[];
  /** Primary target confirmed when the point was selected. */
  primary_venue?: string | null;
  status: PointStatus;
  stage: PointStage | null;
  flags: PointFlags;
  evidence_type: EvidenceType | null;
  conclusion: CardConclusion | null;
  /** Running total in USD (sum of `budget.charged` with this point_id); shown in the project currency. */
  cost_usd: number;
  pinned: boolean;
  history: HistoryEntry[];
  created_at: Timestamp | null;
  updated_at: Timestamp | null;
  revision: number;

  // -- computed by the server for GET /points/{pid} (not stored on the core model) ------------
  /** 0–100 composite for the primary target (`PointService.primary_score`); null when unscored or legacy. */
  composite?: number | null;
  /** Target the composite refers to (`PointService.primary_target`). */
  primary_target?: string | null;
  /** Scored under an older rubric: marked and never ranked with current scores (plan §5.3). */
  legacy_scores?: boolean;
}

/**
 * List row of `GET /workspaces/{ws}/points` — core `PointSummary` (orange_core/points/model.py):
 * flat flags, `conclusion` as the bare verdict, `primary_score` for the primary target,
 * `best_target`/`best_level` = highest target reached.
 */
export interface PointSummary {
  id: string;
  slug: string;
  title: string;
  origin: PointOrigin;
  status: PointStatus;
  stage?: PointStage | null;
  evidence_type?: EvidenceType | null;
  conclusion?: ConclusionValue | null;
  primary_target?: string | null;
  primary_score?: number | null;
  passes_gates?: boolean;
  legacy_scores?: boolean;
  best_target?: string | null;
  best_level?: VenueLevel | null;
  cost_usd: number;
  pinned: boolean;
  needs_input: boolean;
  paused: boolean;
  failed: boolean;
  stale: boolean;
  negative_memory?: boolean;
  /** Requested addition: any dimension has `needs_human_review` (judge disagreement > 1). */
  needs_human_review?: boolean;
  revision: number;
  created_at?: Timestamp | null;
  updated_at?: Timestamp | null;
}

export interface PointListQuery {
  status?: PointStatus | PointStatus[];
  origin?: PointOrigin;
  /** Include archived points (default false on the server). */
  archived?: boolean;
}

/** Body of POST /workspaces/{ws}/points (core `PointService.add_user_point`). */
export interface AddPointRequest {
  /** A single sentence is enough (plan §5.2.1). */
  idea: string;
  title?: string;
  hypothesis?: string;
  method?: string;
  dataset?: string;
  papers?: string[];
  venue?: string;
}

/** Body of POST /workspaces/{ws}/points/{pid}/{action}. */
export interface PointActionRequest {
  /** The revision the UI last saw (stale → 409 `conflict`). */
  revision: number;
  reason?: string;
  /** `select` only: the user confirmed the current research direction (core guard `direction_not_confirmed`). */
  direction_confirmed?: boolean;
  /** `select` only: the primary target venue/tier id (core guard `primary_venue_missing`). */
  primary_venue?: string;
}

// ---------------------------------------------------------------------------------------------
// Questions / inbox (plan §5.6)
// ---------------------------------------------------------------------------------------------

export type QuestionStatus = 'open' | 'answered' | 'cancelled';

export interface Question {
  /** `Q0001` */
  id: string;
  text: string;
  why: string;
  options: string[];
  category: string;
  blocking: boolean;
  point_id?: string | null;
  job_id?: string | null;
  status: QuestionStatus;
  answer?: string | null;
  option_index?: number | null;
  answered_at?: Timestamp | null;
  created_at: Timestamp;
  revision?: number;
}

/**
 * Body of POST …/questions/{qid}/answer (core `QuestionService.answer`). With `option_index` the
 * `answer` may be empty (the option text is used) or the option text followed by a note; it must
 * not name a *different* option.
 */
export interface AnswerRequest {
  answer: string;
  option_index?: number;
}

// ---------------------------------------------------------------------------------------------
// Jobs (plan §5.5)
// ---------------------------------------------------------------------------------------------

export type JobKind = 'explore' | 'verify' | 'scan';
export type JobState =
  | 'pending'
  | 'running'
  | 'waiting_input'
  | 'paused'
  | 'completed'
  | 'failed'
  | 'cancelled'
  | 'orphaned';

export const ACTIVE_JOB_STATES: readonly JobState[] = ['pending', 'running', 'waiting_input', 'paused'];

export interface AgentActivity {
  /** e.g. `explorer.gap`, `novelty_critic`. */
  role: string;
  activity: string;
}

export interface JobProgress {
  round: number;
  max_rounds: number;
  /** e.g. `exploring`, `deduplicating`, `screening`, `scoring`, `verifying`, `assessing`, `reporting`. */
  phase: string;
  agents: AgentActivity[];
  points_added: number;
  points_dropped: number;
  spent: number;
  budget: number | null;
  open_questions: number;
}

export type ExploreDepth = 'quick' | 'standard' | 'deep';

export interface ExploreParams {
  /** Time window in hours. */
  hours: number;
  /** Money limit in the project currency. */
  budget: number;
  max_rounds: number;
  depth: ExploreDepth;
  /** GPU-hour limit for verification experiments (plan §5.5); omitted = no GPU work. */
  gpu_hours?: number;
  /** User consent to keep the computer awake during the window (plan §5.5). */
  prevent_sleep?: boolean;
}

export interface Job {
  /** `J0001` */
  id: string;
  kind: JobKind;
  state: JobState;
  params: Record<string, unknown>;
  progress: JobProgress | null;
  error?: string | null;
  has_report?: boolean;
  created_at: Timestamp;
  updated_at?: Timestamp;
}

export type StartJobRequest =
  | { kind: 'explore'; params: ExploreParams }
  | { kind: 'verify'; params: { ids: string[]; depth?: ExploreDepth } }
  | { kind: 'scan'; params: Record<string, unknown> };

export type JobControl = 'pause' | 'resume' | 'cancel';

// ---------------------------------------------------------------------------------------------
// Direction (plan §5.5)
// ---------------------------------------------------------------------------------------------

export const CHECKLIST_ITEMS = ['domain', 'problem', 'method', 'data', 'metric', 'compute'] as const;
export type ChecklistItem = (typeof CHECKLIST_ITEMS)[number];

export interface ChecklistEntry {
  item: ChecklistItem;
  present: boolean;
  /** What was understood for this item (when present). */
  value?: string | null;
}

/** A sub-direction proposed by the domain scan (plan §5.5, rough directions). */
export interface SubDirection {
  id: string;
  title: string;
  summary?: string | null;
  /** e.g. `low|medium|high`. */
  heat?: string | null;
  competition?: string | null;
  compute?: string | null;
  venue_match?: string | null;
  /** Ticked by the user: exploration covers only selected sub-directions. */
  selected: boolean;
}

export interface Direction {
  text: string;
  checklist: ChecklistEntry[];
  /** `rough` when ≥3 checklist items are missing (plan §5.5). */
  kind?: 'rough' | 'detailed' | null;
  revision: number;
  updated_at?: Timestamp | null;
  last_scan_job_id?: string | null;
  /** Sub-directions proposed by the last domain scan (empty until a scan finished). */
  subdirections?: SubDirection[];
}

export interface PutDirectionRequest {
  text: string;
  /** The revision the edit was based on (stale → 409 `conflict`). */
  revision: number;
}

/** Body of POST /workspaces/{ws}/direction/subdirections. */
export interface SelectSubDirectionsRequest {
  /** Ids of the ticked sub-directions (replaces the previous selection). */
  selected: string[];
  revision: number;
}

// ---------------------------------------------------------------------------------------------
// Venues
// ---------------------------------------------------------------------------------------------

export interface VenueProfile {
  id: string;
  name: string;
  kind: 'venue' | 'tier';
  system?: string | null;
  tier?: string | null;
}

export type TargetPriority = 'primary' | 'secondary' | 'fallback';

export interface VenuesResponse {
  profiles: VenueProfile[];
  /** Configured targets in priority order. */
  targets: { id: string; priority: TargetPriority }[];
}

// ---------------------------------------------------------------------------------------------
// Budget (plan §5.9)
// ---------------------------------------------------------------------------------------------

export interface BudgetSummary {
  currency: 'CNY' | 'USD';
  /** Project limit; `null` = no limit. */
  limit: number | null;
  spent: number;
  by_role?: Record<string, number>;
  by_stage?: Record<string, number>;
  by_point?: Record<string, number>;
}

// ---------------------------------------------------------------------------------------------
// Project config (orange.toml) — subset the web UI reads and patches
// ---------------------------------------------------------------------------------------------

export interface ProjectConfig {
  schema_version: number;
  project: { workspace_id: string; name: string; created_at: Timestamp };
  locale: { ui_locale: UiLocale; agent_language: string; paper_language: string };
  budget: {
    currency: 'CNY' | 'USD';
    usd_to_cny: number;
    project_limit: number | null;
    explore_window: number;
    per_point_verify: number;
    contract_approval_over: number;
  };
  points?: { verify_mode: 'auto' | 'manual'; verify_depth: ExploreDepth; ask_policy: 'balanced' | 'strict' };
  explore?: { max_rounds: number; max_hours: number; top_k: number };
  venues?: { systems: string[]; save_threshold: 'borderline' | 'meets'; targets: { id: string; priority: string }[] };
  [section: string]: unknown;
}

/** Deep-partial JSON merge patch (RFC 7396) of {@link ProjectConfig}. */
export type ConfigPatch = {
  [K in keyof ProjectConfig]?: ProjectConfig[K] extends object ? Partial<ProjectConfig[K]> : ProjectConfig[K];
};

// ---------------------------------------------------------------------------------------------
// Models, providers, non-model APIs (plan §5.7, §5.9)
// ---------------------------------------------------------------------------------------------

export type RoutingScope = 'app' | 'project';
export type RoutingSource = 'task' | 'project' | 'app' | 'unset';

export interface RoleRouting {
  /** Role id, e.g. `orchestrator`, `explorer`, `judge`. */
  role: string;
  /** Effective model `provider:model`, or `null` when unset. */
  model: string | null;
  source: RoutingSource;
  fallbacks: string[];
  /** Per-scope values, when the server reports them. */
  app?: string | null;
  project?: string | null;
}

export type ProviderKind = 'openai-compatible' | 'anthropic-compatible' | 'gemini' | 'local';

export interface ProviderInfo {
  id: string;
  label: string;
  kind: ProviderKind;
  base_url?: string | null;
  /** Present in config. */
  configured: boolean;
  /** An API key is stored in the keyring (never returned). */
  key_present: boolean;
  enabled: boolean;
  region: 'cn' | 'intl' | null;
  preset?: string | null;
}

export interface ModelRouting {
  roles: RoleRouting[];
  providers: ProviderInfo[];
}

export interface PutRoutingRequest {
  scope: RoutingScope;
  /** Required when scope = project. */
  workspace?: WorkspaceId;
  /** role → model (`null` clears the role at this scope). */
  roles: Record<string, string | null>;
  fallbacks?: Record<string, string[]>;
}

export interface ModelInfo {
  /** `provider:model` exact snapshot id. */
  id: string;
  provider: string;
  name: string;
  family?: string | null;
  protocol?: string | null;
  context_window?: number | null;
}

/** Body of PUT /providers/{id}/key (core `ProviderService.set_api_key`): set or replace the key. */
export interface SetProviderKeyRequest {
  /** Sent once; stored in the OS keyring by the server; never echoed back. */
  api_key: string;
}

export interface AddProviderRequest {
  id: string;
  label?: string;
  kind: ProviderKind;
  base_url?: string;
  region?: 'cn' | 'intl';
  /** Sent once; stored in the OS keyring by the server; never echoed back. */
  api_key?: string;
}

export interface ConnectionTestResult {
  ok: boolean;
  latency_ms?: number | null;
  message?: string | null;
  /** Machine-readable failure code (message key `errors.<code>`). */
  code?: string | null;
}

export interface ApiInfo {
  id: string;
  /** e.g. `openalex`, `crossref`, `semantic_scholar`, `unpaywall`, `zotero`. */
  kind: string;
  label?: string | null;
  configured: boolean;
  key_present: boolean;
  mailto?: string | null;
  base_url?: string | null;
  enabled: boolean;
  usage_today?: number | null;
  daily_limit?: number | null;
}

export interface SaveApiRequest {
  id: string;
  kind: string;
  /** Sent once, stored in the keyring; never echoed back. */
  api_key?: string;
  mailto?: string;
  base_url?: string;
  enabled?: boolean;
}

// ---------------------------------------------------------------------------------------------
// Domain events (SSE, ARCHITECTURE.md §4)
// ---------------------------------------------------------------------------------------------

export interface EventActor {
  kind: 'user' | 'agent' | 'system';
  id: string;
}

export interface OrangeEvent<D = Record<string, unknown>> {
  v: number;
  seq: number;
  id: string;
  ts: Timestamp;
  /** `<aggregate>.<past_tense_verb>`, e.g. `point.created`, `job.progress`. */
  type: string;
  actor: EventActor;
  /** Entity id: `P0007`, `Q0003`, `J0001`, … */
  subject: string | null;
  data: D;
  idem?: string | null;
}

/** `data` of `job.progress` (either `{progress, state?}` or a bare progress object). */
export type JobProgressEventData = { progress: Partial<JobProgress>; state?: JobState } | Partial<JobProgress>;

/**
 * Event types the SSE client subscribes to (named `event:` frames need explicit listeners; an
 * unnamed/default frame is also handled). Mirrors the core registries — points/events.py,
 * questions/events.py, budget/events.py, venues/events.py, kb/events.py, events/foundation.py
 * (checked by app/src/__tests__/eventTypes.test.ts) — plus the explore slice from
 * ARCHITECTURE.md §4 (`direction.*`, `job.*`, `report.*`, `memory.*`). Anything missed is caught
 * by the seq-gap detection in sse.ts, which triggers a full refetch.
 */
export const KNOWN_EVENT_TYPES = [
  // foundation
  'workspace.initialized',
  'config.changed',
  // points
  'point.created',
  'point.updated',
  'point.transitioned',
  'point.scored',
  'point.venue_assessed',
  'point.flagged',
  'point.pinned',
  'point.unpinned',
  'point.archived',
  'point.restored',
  'point.purged',
  'point.concluded',
  'point.aged',
  // questions
  'question.created',
  'question.reasked',
  'question.answered',
  'question.cancelled',
  'question.released',
  'question.reminded',
  'assumption.recorded',
  // budget
  'budget.charged',
  'budget.limit_set',
  'budget.raised',
  // venues
  'venue.imported',
  'venue.targets_changed',
  // knowledge base
  'kb.pack_added',
  'kb.files_added',
  'kb.indexed',
  // explore slice (direction, jobs, reports, memory)
  'direction.set',
  'direction.updated',
  'direction.clarified',
  'direction.scanned',
  'direction.subdirections_selected',
  'job.created',
  'job.started',
  'job.progress',
  'job.paused',
  'job.resumed',
  'job.waiting_input',
  'job.completed',
  'job.failed',
  'job.cancelled',
  'job.orphaned',
  'report.created',
  'memory.recorded',
] as const;
