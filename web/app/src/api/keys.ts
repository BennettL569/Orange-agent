import type { JobKind, QuestionStatus, WorkspaceId } from '@orange/sdk';

/** React Query keys. Everything workspace-scoped starts with `['ws', id]` so it can be invalidated as a group. */
export const qk = {
  workspaces: () => ['workspaces'] as const,
  ws: (ws: WorkspaceId) => ['ws', ws] as const,
  summary: (ws: WorkspaceId) => ['ws', ws, 'summary'] as const,
  points: (ws: WorkspaceId) => ['ws', ws, 'points'] as const,
  pointList: (ws: WorkspaceId, archived: boolean) => ['ws', ws, 'points', 'list', { archived }] as const,
  point: (ws: WorkspaceId, pid: string) => ['ws', ws, 'points', 'detail', pid] as const,
  /** Experiment plans, next to the runs and the card they are compared with. */
  plans: (ws: WorkspaceId) => ['ws', ws, 'plans'] as const,
  plan: (ws: WorkspaceId, pid: string) => ['ws', ws, 'plans', pid] as const,
  planView: (ws: WorkspaceId, pid: string) => ['ws', ws, 'plans', pid, 'view'] as const,
  planSheet: (ws: WorkspaceId, pid: string, which: number | 'draft', locale: string) => ['ws', ws, 'plans', pid, 'sheet', which, locale] as const,
  /** What a plan says about evidence while the user still chooses it. */
  planEvidence: (ws: WorkspaceId, pid: string, request: unknown) => ['ws', ws, 'plans', pid, 'evidence', request] as const,
  /** What the explorers are told about the user's opinions (from points, the config and imports). */
  judgement: (ws: WorkspaceId) => ['ws', ws, 'judgement'] as const,
  /** The next research point to rate blind. No event refreshes it: the card must not change while the user reads. */
  nextRating: (ws: WorkspaceId) => ['ws', ws, 'next-rating'] as const,
  questions: (ws: WorkspaceId) => ['ws', ws, 'questions'] as const,
  questionList: (ws: WorkspaceId, status: QuestionStatus | 'all') => ['ws', ws, 'questions', status] as const,
  jobs: (ws: WorkspaceId) => ['ws', ws, 'jobs'] as const,
  jobList: (ws: WorkspaceId, kind?: JobKind) => ['ws', ws, 'jobs', 'list', kind ?? 'all'] as const,
  job: (ws: WorkspaceId, jid: string) => ['ws', ws, 'jobs', 'detail', jid] as const,
  report: (ws: WorkspaceId, jid: string) => ['ws', ws, 'report', jid] as const,
  direction: (ws: WorkspaceId) => ['ws', ws, 'direction'] as const,
  config: (ws: WorkspaceId) => ['ws', ws, 'config'] as const,
  cache: (ws: WorkspaceId) => ['ws', ws, 'cache'] as const,
  history: (ws: WorkspaceId) => ['ws', ws, 'history'] as const,
  historyList: (ws: WorkspaceId, limit: number) => ['ws', ws, 'history', 'list', { limit }] as const,
  historyPreview: (ws: WorkspaceId, commit: string) => ['ws', ws, 'history', 'preview', commit] as const,
  budget: (ws: WorkspaceId) => ['ws', ws, 'budget'] as const,
  /** Under `budget`, so every `budget.*` event refreshes the cost baseline too. */
  budgetReport: (ws: WorkspaceId) => ['ws', ws, 'budget', 'report'] as const,
  runs: (ws: WorkspaceId) => ['ws', ws, 'runs'] as const,
  runList: (ws: WorkspaceId, point?: string) => ['ws', ws, 'runs', 'list', point ?? 'all'] as const,
  /** The Experiments page's filtered run list (experiment / point / mark kept in the URL). */
  runFilteredList: (ws: WorkspaceId, query: { experiment?: string; point?: string; mark?: string }) =>
    ['ws', ws, 'runs', 'filtered', query.experiment ?? 'all', query.point ?? 'all', query.mark ?? 'all'] as const,
  /** Experiments, run detail, curves and the ledger live under `runs` so `run.*` events refresh them. */
  experiments: (ws: WorkspaceId) => ['ws', ws, 'runs', 'experiments'] as const,
  run: (ws: WorkspaceId, rid: string) => ['ws', ws, 'runs', 'detail', rid] as const,
  runCurves: (ws: WorkspaceId, rid: string, metrics?: string[]) =>
    ['ws', ws, 'runs', 'curves', rid, metrics && metrics.length > 0 ? [...metrics].sort().join(',') : 'all'] as const,
  ledger: (ws: WorkspaceId, query: Record<string, unknown> = {}) => ['ws', ws, 'runs', 'ledger', query] as const,
  /** Dataset registry + data manifest (`dataset.*` events; run imports change `runs_data_differs`). */
  datasets: (ws: WorkspaceId) => ['ws', ws, 'datasets'] as const,
  /** Figures and tables of `results/` (files, no events: refreshed after Orange's own changes and run marks). */
  results: (ws: WorkspaceId) => ['ws', ws, 'results'] as const,
  figures: (ws: WorkspaceId) => ['ws', ws, 'results', 'figures'] as const,
  figure: (ws: WorkspaceId, name: string) => ['ws', ws, 'results', 'figures', 'detail', name] as const,
  tables: (ws: WorkspaceId) => ['ws', ws, 'results', 'tables'] as const,
  table: (ws: WorkspaceId, name: string) => ['ws', ws, 'results', 'tables', 'detail', name] as const,
  venues: (ws: WorkspaceId, locale?: string) => (locale ? (['ws', ws, 'venues', locale] as const) : (['ws', ws, 'venues'] as const)),
  /** Paper projects: every `paper.*` event invalidates the whole group (lists, details and their parts). */
  papers: (ws: WorkspaceId) => ['ws', ws, 'papers'] as const,
  paperList: (ws: WorkspaceId, all: boolean) => ['ws', ws, 'papers', 'list', { all }] as const,
  paper: (ws: WorkspaceId, pid: string) => ['ws', ws, 'papers', 'detail', pid] as const,
  /** A part of one paper's page (gates, outline, sections, ai-use, reviews …), under the paper's key. */
  paperPart: (ws: WorkspaceId, pid: string, part: string, arg: string | number | null = null) =>
    ['ws', ws, 'papers', 'detail', pid, part, arg] as const,
  /** The reference library (`reference.*` events invalidate the group). */
  references: (ws: WorkspaceId) => ['ws', ws, 'references'] as const,
  referenceList: (ws: WorkspaceId, status: string) => ['ws', ws, 'references', 'list', status] as const,
  referenceText: (ws: WorkspaceId, citekey: string) => ['ws', ws, 'references', 'text', citekey] as const,
  appConfig: () => ['app-config'] as const,
  /** Installed version and the last update check (`GET /updates`; app-level). */
  updates: () => ['updates'] as const,
  /** Imported / downloaded ranking lists (app-level: `~/.orange/venues/imports`). */
  rankLists: (locale?: string) => (locale ? (['rank-lists', locale] as const) : (['rank-lists'] as const)),
  routing: (ws?: WorkspaceId) => ['routing', ws ?? 'app'] as const,
  models: () => ['models'] as const,
  providers: () => ['providers'] as const,
  providerModels: (pid?: string) => (pid ? (['provider-models', pid] as const) : (['provider-models'] as const)),
  providerUsage: (pid: string, ws?: WorkspaceId) => ['provider-usage', pid, ws ?? 'app'] as const,
  apis: () => ['apis'] as const,
  compute: (ws?: WorkspaceId) => ['compute', ws ?? 'app'] as const,
  /** Data-flow report (depends on the app config, the providers and the project's privacy modes). */
  dataflow: (ws?: WorkspaceId) => ['dataflow', ws ?? 'app'] as const,
  crashReports: () => ['crash-reports'] as const,
  crashReport: (id: string) => ['crash-reports', id] as const,
  permissions: (ws?: WorkspaceId) => ['permissions', ws ?? 'app'] as const,
  /** Chat conversations (the server-held history); refreshed after every run, rename and delete. */
  conversations: (ws: WorkspaceId) => ['ws', ws, 'conversations'] as const,
  conversation: (ws: WorkspaceId, cid: string) => ['ws', ws, 'conversations', 'detail', cid] as const,
  /** Skills: effective list, builtin overrides, and per-skill diff / scripts (app- or workspace-scoped). */
  skills: (ws?: WorkspaceId) => ['skills', ws ?? 'app'] as const,
  skillOverrides: (ws?: WorkspaceId) => ['skills', ws ?? 'app', 'overrides'] as const,
  skillDiff: (ws: WorkspaceId | undefined, name: string, scope?: string) =>
    ['skills', ws ?? 'app', 'diff', name, scope ?? 'auto'] as const,
  skillScripts: (ws: WorkspaceId | undefined, name: string, scope?: string) =>
    ['skills', ws ?? 'app', 'scripts', name, scope ?? 'auto'] as const,
};
