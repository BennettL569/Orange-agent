/**
 * The experiment plan of a research point (`plans` routes). Every change answers with the whole view, so its
 * numbers (`draft_seq`, `plan_seq`) for the next change come from there.
 */
import { useMemo } from 'react';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { isApiError, type EvidenceRequest, type MatchPlanRequest, type PlanContent, type PlanPage, type PlanVerdictRequest, type WorkspaceId } from '@orange/sdk';
import { useT } from '../i18n/useT';
import { useClient } from '../services';
import { qk } from './keys';

export const usePlan = (ws: WorkspaceId, pid: string, enabled = true) => {
  const client = useClient();
  return useQuery({ queryKey: qk.planView(ws, pid), queryFn: () => client.getPlan(ws, pid), enabled: enabled && pid !== '' });
};

/** The sheet as Markdown: of a version, or of what a lock would lock now. */
export const usePlanSheet = (ws: WorkspaceId, pid: string, which: number | 'draft') => {
  const client = useClient();
  const { locale } = useT();
  return useQuery({
    queryKey: qk.planSheet(ws, pid, which, locale),
    queryFn: () => client.getPlanSheet(ws, pid, { ...(which === 'draft' ? { draft: true } : { version: which }), locale }),
  });
};

/** What the plan says about evidence that the user is still choosing: a preview in the background. */
export const usePlanEvidence = (ws: WorkspaceId, pid: string, request: EvidenceRequest | null) => {
  const client = useClient();
  return useQuery({
    queryKey: qk.planEvidence(ws, pid, request),
    queryFn: () => client.previewEvidence(ws, pid, request!),
    enabled: request !== null,
    retry: false,
  });
};

/** The changes of one page, one after the other: so they never conflict with each other. */
export function usePlanWrites(ws: WorkspaceId, pid: string) {
  const client = useClient();
  const qc = useQueryClient();
  return useMemo(() => {
    let last: Promise<unknown> = Promise.resolve();
    /** What `plan_seq` became by answers of this page: one that was begun before another of them is no conflict. */
    const own = new Map<number, number>();
    const enqueue = (write: () => Promise<PlanPage>): Promise<PlanPage> => {
      const task = last.then(async () => {
        const view = await write().catch((error: unknown) => {
          // somebody else was first: show what is there now
          if (isApiError(error) && error.isConflict) {
            own.clear();
            void qc.invalidateQueries({ queryKey: qk.plan(ws, pid) });
          }
          throw error;
        });
        // a view that was asked for before this change must not land after it
        await qc.cancelQueries({ queryKey: qk.planView(ws, pid) });
        qc.setQueryData(qk.planView(ws, pid), view);
        void qc.invalidateQueries({ queryKey: [...qk.plan(ws, pid), 'sheet'] });
        void qc.invalidateQueries({ queryKey: qk.experiments(ws) }); // a first lock may open one
        return view;
      });
      last = task.catch(() => undefined);
      return task;
    };
    return {
      /** `seq`: the number of the draft that `plan` was written from. */
      save: (plan: PlanContent | null, seq: () => number) => enqueue(() => client.savePlan(ws, pid, { plan, draft_seq: seq() })),
      /** Locks what `view` stands for, or conflicts. */
      lock: (view: PlanPage, body: { reason: string; count_earlier_runs: boolean }) =>
        enqueue(() => client.lockPlan(ws, pid, { ...body, draft_seq: view.draft_seq, plan_seq: view.plan_seq })),
      /** `seq`: the `plan_seq` of the view that the answer was written from. */
      match: (body: Omit<MatchPlanRequest, 'plan_seq'>, seq: number) =>
        enqueue(async () => {
          let from = seq;
          for (let next = own.get(from); next !== undefined; next = own.get(from)) from = next;
          const view = await client.matchPlan(ws, pid, { ...body, plan_seq: from });
          if (view.plan_seq !== from) own.set(from, view.plan_seq);
          return view;
        }),
      judge: (body: PlanVerdictRequest) => enqueue(() => client.judgePlan(ws, pid, body)),
    };
  }, [client, qc, ws, pid]);
}

export type PlanWrites = ReturnType<typeof usePlanWrites>;
