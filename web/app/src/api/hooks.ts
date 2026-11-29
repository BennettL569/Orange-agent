import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useIntl } from 'react-intl';
import { ACTIVE_JOB_STATES } from '@orange/sdk';
import type {
  AddPointRequest,
  AddProviderRequest,
  AnswerRequest,
  AppConfigPatch,
  ConfigPatch,
  JobControl,
  JobKind,
  JobState,
  OrangeClient,
  PackRequest,
  PointAction,
  PointActionRequest,
  PutRoutingRequest,
  QuestionStatus,
  ResearchPoint,
  SaveApiRequest,
  SaveComputeBackendRequest,
  SelectSubDirectionsRequest,
  StartJobRequest,
  WorkspaceId,
} from '@orange/sdk';
import type { OneTimeSecret } from '../lib/secret';
import { useClient } from '../services';
import { qk } from './keys';

// -- queries ------------------------------------------------------------------------------------

export const useWorkspaces = () => {
  const client = useClient();
  return useQuery({ queryKey: qk.workspaces(), queryFn: () => client.listWorkspaces() });
};

export const useSummary = (ws: WorkspaceId, enabled = true) => {
  const client = useClient();
  return useQuery({ queryKey: qk.summary(ws), queryFn: () => client.getWorkspace(ws), enabled: enabled && Boolean(ws) });
};

export const usePoints = (ws: WorkspaceId, archived = false) => {
  const client = useClient();
  return useQuery({ queryKey: qk.pointList(ws, archived), queryFn: () => client.listPoints(ws, { archived }) });
};

export const usePoint = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  return useQuery({ queryKey: qk.point(ws, pid), queryFn: () => client.getPoint(ws, pid) });
};

export const useQuestions = (ws: WorkspaceId, status: QuestionStatus | 'all' = 'open') => {
  const client = useClient();
  return useQuery({ queryKey: qk.questionList(ws, status), queryFn: () => client.listQuestions(ws, status) });
};

export const useJobs = (ws: WorkspaceId, kind?: JobKind) => {
  const client = useClient();
  return useQuery({ queryKey: qk.jobList(ws, kind), queryFn: () => client.listJobs(ws, kind) });
};

export const useJob = (ws: WorkspaceId, jid: string | undefined) => {
  const client = useClient();
  return useQuery({
    queryKey: qk.job(ws, jid ?? ''),
    queryFn: () => client.getJob(ws, jid!),
    enabled: Boolean(jid),
  });
};

export const useReport = (ws: WorkspaceId, jid: string, enabled: boolean) => {
  const client = useClient();
  return useQuery({ queryKey: qk.report(ws, jid), queryFn: () => client.getJobReport(ws, jid), enabled });
};

export const useDirection = (ws: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.direction(ws), queryFn: () => client.getDirection(ws) });
};

export const useConfig = (ws: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.config(ws), queryFn: () => client.getConfig(ws) });
};

export const useBudget = (ws: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.budget(ws), queryFn: () => client.getBudget(ws) });
};

/** Cost baseline of the whole project (`orange budget report`). */
export const useBudgetReport = (ws: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.budgetReport(ws), queryFn: () => client.getBudgetReport(ws) });
};

/** Export a writing package to the workspace's `papers/packs/` (`orange paper pack`). */
export const useExportPack = (ws: WorkspaceId) => {
  const client = useClient();
  return useMutation({ mutationFn: (body: PackRequest) => client.exportPack(ws, body) });
};

/** Venue / tier profiles + configured targets; profile names in the current UI language. */
export const useVenues = (ws: WorkspaceId) => {
  const client = useClient();
  const { locale } = useIntl();
  return useQuery({ queryKey: qk.venues(ws, locale), queryFn: () => client.getVenues(ws, locale), staleTime: 5 * 60_000 });
};

/** App-level settings (`~/.orange/config.toml`, without secrets). */
export const useAppConfig = () => {
  const client = useClient();
  return useQuery({ queryKey: qk.appConfig(), queryFn: () => client.getAppConfig() });
};

export const useRouting = (ws?: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.routing(ws), queryFn: () => client.getRouting(ws) });
};

export const useModels = () => {
  const client = useClient();
  return useQuery({ queryKey: qk.models(), queryFn: () => client.listModels(), staleTime: 10 * 60_000 });
};

export const useProviders = () => {
  const client = useClient();
  return useQuery({ queryKey: qk.providers(), queryFn: () => client.listProviders() });
};

export const useApis = () => {
  const client = useClient();
  return useQuery({ queryKey: qk.apis(), queryFn: () => client.listApis() });
};

/** Compute servers; with `ws` the project's default backend is marked. */
export const useComputeBackends = (ws?: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.compute(ws), queryFn: () => client.listComputeBackends(ws || undefined) });
};

/** Runs (imported results) of a workspace, optionally of one research point. Read-only in the web UI. */
export const useRuns = (ws: WorkspaceId, point?: string) => {
  const client = useClient();
  return useQuery({ queryKey: qk.runList(ws, point), queryFn: () => client.listRuns(ws, { point }) });
};

// -- mutations ----------------------------------------------------------------------------------

export const usePointAction = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: {
      point: Pick<ResearchPoint, 'id' | 'revision'>;
      action: PointAction;
      /** Extra body fields, e.g. `select`: `{direction_confirmed, primary_venue}`. */
      extra?: Omit<PointActionRequest, 'revision'>;
    }) => {
      const updated = await client.pointAction(ws, v.point.id, v.action, { revision: v.point.revision, ...v.extra });
      // `verify` only queues the point; like `orange point verify`, start a verification job unless
      // an exploration (which verifies queued points itself) or a verification of this point runs.
      if (v.action === 'verify' && updated && updated.status === 'queued') await startVerification(client, ws, updated.id);
      return updated;
    },
    onSuccess: (updated) => {
      if (updated) qc.setQueryData(qk.point(ws, updated.id), updated);
    },
    onSettled: (_data, _err, v) => {
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
      if (v.action === 'verify') void qc.invalidateQueries({ queryKey: qk.jobs(ws) });
    },
  });
};

/** Job states in which an exploration verifies queued points by itself. */
const EXPLORING: readonly JobState[] = ['pending', 'running', 'waiting_input'];

async function startVerification(client: OrangeClient, ws: WorkspaceId, pid: string): Promise<void> {
  const jobs = await client.listJobs(ws);
  const busy = jobs.some(
    (j) =>
      (j.kind === 'explore' && EXPLORING.includes(j.state)) ||
      (j.kind === 'verify' &&
        ACTIVE_JOB_STATES.includes(j.state) &&
        Array.isArray(j.params?.point_ids) &&
        (j.params.point_ids as unknown[]).includes(pid)),
  );
  if (!busy) await client.batchVerify(ws, [pid]);
}

export const useAddPoint = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: AddPointRequest) => client.addPoint(ws, body),
    onSuccess: (p) => qc.setQueryData(qk.point(ws, p.id), p),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
    },
  });
};

export const useAnswerQuestion = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { qid: string; body: AnswerRequest }) => client.answerQuestion(ws, v.qid, v.body),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.questions(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
    },
  });
};

export const useStartJob = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: StartJobRequest) => client.startJob(ws, body),
    onSuccess: (job) => qc.setQueryData(qk.job(ws, job.id), job),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.jobs(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
    },
  });
};

export const useJobControl = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { jid: string; control: JobControl }) => client.controlJob(ws, v.jid, v.control),
    onSuccess: (job) => qc.setQueryData(qk.job(ws, job.id), job),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.jobs(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
    },
  });
};

export const usePutDirection = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    /** `revision` = the revision the edit was based on, not the latest fetched one. */
    mutationFn: (v: { text: string; revision: number }) => client.putDirection(ws, v),
    onSuccess: (dir) => qc.setQueryData(qk.direction(ws), dir),
  });
};

export const useSelectSubdirections = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: SelectSubDirectionsRequest) => client.selectSubdirections(ws, body),
    onSuccess: (dir) => qc.setQueryData(qk.direction(ws), dir),
  });
};

export const useScanDirection = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => client.scanDirection(ws),
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.jobs(ws) }),
  });
};

export const usePatchConfig = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (patch: ConfigPatch) => client.patchConfig(ws, patch),
    onSuccess: (cfg) => {
      qc.setQueryData(qk.config(ws), cfg);
      void qc.invalidateQueries({ queryKey: qk.budget(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
    },
  });
};

export const usePatchAppConfig = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (patch: AppConfigPatch) => client.patchAppConfig(patch),
    onSuccess: (cfg) => qc.setQueryData(qk.appConfig(), cfg),
    onSettled: () => {
      // App defaults feed the effective routing and the provider list.
      void qc.invalidateQueries({ queryKey: ['routing'] });
    },
  });
};

export const usePutRouting = (ws?: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: PutRoutingRequest) => client.putRouting(body),
    onSuccess: (routing) => qc.setQueryData(qk.routing(ws), routing),
    onSettled: () => void qc.invalidateQueries({ queryKey: ['routing'] }),
  });
};

// Mutations that carry an API key: the key travels in a OneTimeSecret (emptied when sent, never
// serialised), and `gcTime: 0` drops the finished mutation from the cache as soon as no component
// observes it. Nothing key-related survives in the browser.

export const useAddProvider = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    gcTime: 0,
    mutationFn: (v: { body: Omit<AddProviderRequest, 'api_key'>; key?: OneTimeSecret }) =>
      client.addProvider({ ...v.body, api_key: v.key?.take() }),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.providers() });
      void qc.invalidateQueries({ queryKey: ['routing'] });
      void qc.invalidateQueries({ queryKey: qk.models() });
    },
  });
};

export const useSetProviderKey = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    gcTime: 0,
    mutationFn: (v: { id: string; key: OneTimeSecret }) => client.setProviderKey(v.id, { api_key: v.key.take() ?? '' }),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.providers() });
      void qc.invalidateQueries({ queryKey: ['routing'] });
    },
  });
};

export const useTestProvider = () => {
  const client = useClient();
  return useMutation({ mutationFn: (pid: string) => client.testProvider(pid) });
};

export const useSaveApi = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    gcTime: 0,
    mutationFn: (v: { body: Omit<SaveApiRequest, 'api_key'>; key?: OneTimeSecret }) =>
      client.saveApi({ ...v.body, api_key: v.key?.take() }),
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.apis() }),
  });
};

export const useSaveComputeBackend = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { id: string; body: SaveComputeBackendRequest }) => client.saveComputeBackend(v.id, v.body),
    onSettled: () => void qc.invalidateQueries({ queryKey: ['compute'] }),
  });
};

export const useRemoveComputeBackend = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => client.removeComputeBackend(id),
    onSettled: () => void qc.invalidateQueries({ queryKey: ['compute'] }),
  });
};

export const useTestComputeBackend = () => {
  const client = useClient();
  return useMutation({ mutationFn: (id: string) => client.testComputeBackend(id) });
};

export const useSetProviderSelfHosted = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { id: string; selfHosted: boolean }) => client.setProviderSelfHosted(v.id, v.selfHosted),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.providers() });
      void qc.invalidateQueries({ queryKey: ['routing'] });
    },
  });
};

export const useTestApi = () => {
  const client = useClient();
  return useMutation({ mutationFn: (aid: string) => client.testApi(aid) });
};
