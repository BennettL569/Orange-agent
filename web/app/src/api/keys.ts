import type { JobKind, QuestionStatus, WorkspaceId } from '@orange/sdk';

/** React Query keys. Everything workspace-scoped starts with `['ws', id]` so it can be invalidated as a group. */
export const qk = {
  workspaces: () => ['workspaces'] as const,
  ws: (ws: WorkspaceId) => ['ws', ws] as const,
  summary: (ws: WorkspaceId) => ['ws', ws, 'summary'] as const,
  points: (ws: WorkspaceId) => ['ws', ws, 'points'] as const,
  pointList: (ws: WorkspaceId, archived: boolean) => ['ws', ws, 'points', 'list', { archived }] as const,
  point: (ws: WorkspaceId, pid: string) => ['ws', ws, 'points', 'detail', pid] as const,
  questions: (ws: WorkspaceId) => ['ws', ws, 'questions'] as const,
  questionList: (ws: WorkspaceId, status: QuestionStatus | 'all') => ['ws', ws, 'questions', status] as const,
  jobs: (ws: WorkspaceId) => ['ws', ws, 'jobs'] as const,
  jobList: (ws: WorkspaceId, kind?: JobKind) => ['ws', ws, 'jobs', 'list', kind ?? 'all'] as const,
  job: (ws: WorkspaceId, jid: string) => ['ws', ws, 'jobs', 'detail', jid] as const,
  report: (ws: WorkspaceId, jid: string) => ['ws', ws, 'report', jid] as const,
  direction: (ws: WorkspaceId) => ['ws', ws, 'direction'] as const,
  config: (ws: WorkspaceId) => ['ws', ws, 'config'] as const,
  budget: (ws: WorkspaceId) => ['ws', ws, 'budget'] as const,
  /** Under `budget`, so every `budget.*` event refreshes the cost baseline too. */
  budgetReport: (ws: WorkspaceId) => ['ws', ws, 'budget', 'report'] as const,
  runs: (ws: WorkspaceId) => ['ws', ws, 'runs'] as const,
  runList: (ws: WorkspaceId, point?: string) => ['ws', ws, 'runs', 'list', point ?? 'all'] as const,
  venues: (ws: WorkspaceId, locale?: string) => (locale ? (['ws', ws, 'venues', locale] as const) : (['ws', ws, 'venues'] as const)),
  appConfig: () => ['app-config'] as const,
  routing: (ws?: WorkspaceId) => ['routing', ws ?? 'app'] as const,
  models: () => ['models'] as const,
  providers: () => ['providers'] as const,
  apis: () => ['apis'] as const,
  compute: (ws?: WorkspaceId) => ['compute', ws ?? 'app'] as const,
};
