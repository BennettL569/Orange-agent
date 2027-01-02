/**
 * Queries and mutations of the experiment-data pages (Experiments, run detail) and the paper values
 * view / external manuscript review (docs/dev/COMPUTE.md, docs/dev/WRITING.md part 4). Kept apart from
 * hooks.ts so the runs API surface stays in one place. Run keys live under `['ws', ws, 'runs']` so the
 * existing `run.*` live invalidation refreshes them; paper values live under the paper's key group.
 */
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import type {
  ExternalReviewRequest,
  ImportRunRequest,
  LedgerQuery,
  MarkRunRequest,
  WorkspaceId,
} from '@orange/sdk';
import { useClient } from '../services';
import { qk } from './keys';

// -- experiments and runs -----------------------------------------------------------------------

export const useExperiments = (ws: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.experiments(ws), queryFn: () => client.listExperiments(ws) });
};

/** The Experiments page's run list (filters kept in the URL search params). */
export const useRunsFiltered = (ws: WorkspaceId, query: { experiment?: string; point?: string; mark?: string }) => {
  const client = useClient();
  return useQuery({
    queryKey: qk.runFilteredList(ws, query),
    queryFn: () => client.listRuns(ws, { experiment: query.experiment, point: query.point, mark: query.mark as never }),
  });
};

export const useRun = (ws: WorkspaceId, rid: string) => {
  const client = useClient();
  return useQuery({ queryKey: qk.run(ws, rid), queryFn: () => client.getRun(ws, rid), enabled: Boolean(rid) });
};

/** Metric curves of one run (read-only); `metrics` filters, default all. */
export const useRunCurves = (ws: WorkspaceId, rid: string, metrics?: string[], enabled = true) => {
  const client = useClient();
  return useQuery({
    queryKey: qk.runCurves(ws, rid, metrics),
    queryFn: () => client.getRunCurves(ws, rid, metrics),
    enabled: enabled && Boolean(rid),
  });
};

/** The evidence ledger, oldest first, with filters and "show more" pagination. */
export const useLedger = (ws: WorkspaceId, query: LedgerQuery, enabled = true) => {
  const client = useClient();
  return useQuery({ queryKey: qk.ledger(ws, query as Record<string, unknown>), queryFn: () => client.listLedger(ws, query), enabled });
};

export const LEDGER_PAGE_SIZE = 200;

/** The ledger with "Show more" pagination (offset pages accumulated). */
export const useLedgerInfinite = (ws: WorkspaceId, query: Omit<LedgerQuery, 'limit' | 'offset'>, enabled = true) => {
  const client = useClient();
  return useInfiniteQuery({
    queryKey: qk.ledger(ws, { ...query, paged: true } as Record<string, unknown>),
    initialPageParam: 0,
    queryFn: ({ pageParam }) => client.listLedger(ws, { ...query, limit: LEDGER_PAGE_SIZE, offset: pageParam }),
    getNextPageParam: (lastPage, allPages) => {
      const loaded = allPages.reduce((n, p) => n + p.items.length, 0);
      return loaded < lastPage.total ? loaded : undefined;
    },
    enabled,
  });
};

/** After a run mark / import: the run lists, the figures/tables that name runs, and paper values. */
function useRunsSettled(ws: WorkspaceId) {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: qk.runs(ws) });
    void qc.invalidateQueries({ queryKey: qk.plans(ws) });
    void qc.invalidateQueries({ queryKey: qk.results(ws) });
    void qc.invalidateQueries({ queryKey: qk.datasets(ws) });
    void qc.invalidateQueries({ queryKey: qk.papers(ws) });
    void qc.invalidateQueries({ queryKey: qk.summary(ws) });
  };
}

/** Mark a run for_paper / void / none (void needs a reason and is final); a stale revision → 409. */
export const useMarkRun = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useRunsSettled(ws);
  return useMutation({
    mutationFn: (v: { rid: string; body: MarkRunRequest }) => client.markRun(ws, v.rid, v.body),
    onSettled: settled,
  });
};

/** Import a folder of results computed elsewhere (may take long: the client sets no timeout). */
export const useImportRun = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useRunsSettled(ws);
  return useMutation({ mutationFn: (body: ImportRunRequest) => client.importRun(ws, body), onSettled: settled });
};

// -- paper values (read-only view + the write POST) ----------------------------------------------

/** The paper's ledger values with the keys the body uses; under the paper's key group (`paper.*` refresh). */
export const usePaperValues = (ws: WorkspaceId, pid: string, enabled = true) => {
  const client = useClient();
  return useQuery({ queryKey: qk.paperPart(ws, pid, 'values'), queryFn: () => client.getPaperValues(ws, pid), enabled });
};

/** Regenerate orange-values.tex / values.json (the POST); refetches the read-only view afterwards. */
export const useWritePaperValues = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => client.writePaperValues(ws, pid),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.paperPart(ws, pid, 'values') });
      void qc.invalidateQueries({ queryKey: qk.papers(ws) });
    },
  });
};

// -- external manuscript review ------------------------------------------------------------------

/** The preflight: reviewer models, whether a remote primary needs confirmation, the publishers' warning. */
export const useExternalReviewPlan = (ws: WorkspaceId, enabled = true) => {
  const client = useClient();
  return useQuery({ queryKey: qk.paperPart(ws, 'external', 'plan'), queryFn: () => client.getExternalReviewPlan(ws), enabled });
};

/**
 * Review someone else's manuscript. A mutation (not a query) so nothing of the manuscript or its
 * review stays in the query cache after the dialog closes; `gcTime: 0` drops it as soon as unobserved.
 */
export const useReviewExternal = (ws: WorkspaceId) => {
  const client = useClient();
  return useMutation({ gcTime: 0, mutationFn: (body: ExternalReviewRequest) => client.reviewExternal(ws, body) });
};
