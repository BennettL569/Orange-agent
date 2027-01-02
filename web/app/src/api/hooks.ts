import { useEffect, useRef } from 'react';
import { useInfiniteQuery, useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { useIntl } from 'react-intl';
import { ACTIVE_JOB_STATES } from '@orange/sdk';
import type {
  ProfileLayer,
  EvidenceRequest,
  AcceptPaperFormatRequest,
  AcceptReviewRequest,
  AddPaperTemplateRequest,
  AddPointRequest,
  PdfUpload,
  AddProviderRequest,
  EditProviderRequest,
  ProviderInfo,
  ProviderModel,
  ProviderModels,
  TestProviderRequest,
  AddReferenceRequest,
  AnswerRequest,
  AppConfigPatch,
  CacheLocationKind,
  CheckRetractionsRequest,
  CiteSupportPaperRequest,
  ConfigPatch,
  ConfirmScriptsRequest,
  KeepSkillRequest,
  OverrideSkillRequest,
  RenameConversationRequest,
  SkillScope,
  CreatePaperRequest,
  ExportPaperWordRequest,
  ImportRankListRequest,
  ExploreDepth,
  FetchFulltextRequest,
  ImportPointsRequest,
  ImportReferencesRequest,
  Job,
  JobControl,
  JobKind,
  JobState,
  LedgerItem,
  LedgerQuery,
  MarkPaperRequest,
  OrangeClient,
  OutlineActionRequest,
  PackRequest,
  PaperFormatRequest,
  PaperTemplateDetail,
  PlanPage,
  PointAction,
  PointActionRequest,
  PointPatch,
  PutRoutingRequest,
  QuestionStatus,
  RaiseBudgetRequest,
  RateRequest,
  ReferenceStatusFilter,
  ResearchPoint,
  ReviewPaperRequest,
  SaveApiRequest,
  SaveComputeBackendRequest,
  ScoreDimension,
  SelectSubDirectionsRequest,
  SkipRatingRequest,
  StartJobRequest,
  WorkspaceId,
  WritePaperRequest,
} from '@orange/sdk';
import { authStore } from '../auth/authStore';
import { readAsBase64 } from '../lib/files';
import type { OneTimeSecret } from '../lib/secret';
import { useClient } from '../services';
import { qk } from './keys';

/**
 * When to ask again for something that is polled every `ms`: never while the session has ended (the next
 * sign-in loads everything again), and after a longer wait each time that no answer came.
 */
const pollAfter = (ms: number, { state }: { state: { data?: unknown; dataUpdatedAt: number; errorUpdatedAt: number } }): number | false =>
  state.data !== undefined && !authStore.unauthorized && Math.min(Math.max(ms, state.errorUpdatedAt - state.dataUpdatedAt), ms * 16);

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

/** The configuration as far as another part of the page has fetched it ({@link useConfig}): follows it, and never
 * asks for it itself. It names the same `queryFn`: observers share one query, and one without it is an error. */
export const useFetchedConfig = (ws: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.config(ws), queryFn: () => client.getConfig(ws), enabled: false });
};

/** Cache location and size (`GET /workspaces/{ws}/cache`). */
export const useCache = (ws: WorkspaceId, enabled = true) => {
  const client = useClient();
  return useQuery({ queryKey: qk.cache(ws), queryFn: () => client.getCache(ws), enabled: enabled && Boolean(ws) });
};

/** Move `.orange-cache/` to this computer (`home`) or back into the workspace (`workspace`). */
export const useMoveCache = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (to: CacheLocationKind) => client.moveCache(ws, to),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
      void qc.invalidateQueries({ queryKey: qk.cache(ws) });
      void qc.invalidateQueries({ queryKey: qk.workspaces() });
    },
  });
};

export const HISTORY_PAGE_SIZE = 50;

/** Saved versions of the workspace, newest first, with "load more" pagination via `skip`. */
export const useHistory = (ws: WorkspaceId, limit = HISTORY_PAGE_SIZE) => {
  const client = useClient();
  return useInfiniteQuery({
    queryKey: qk.historyList(ws, limit),
    initialPageParam: 0,
    queryFn: ({ pageParam }) => client.listHistory(ws, { limit, skip: pageParam }),
    getNextPageParam: (lastPage, allPages) => {
      if (!lastPage.has_more) return undefined;
      return allPages.reduce((sum, page) => sum + page.items.length, 0);
    },
    enabled: Boolean(ws),
  });
};

/** Preview of rolling back to `commit` (changed files, active jobs, blockers); changes nothing. */
export const useRollbackPreview = (ws: WorkspaceId, commit: string | null) => {
  const client = useClient();
  return useQuery({
    queryKey: qk.historyPreview(ws, commit ?? ''),
    queryFn: () => client.previewRollback(ws, commit!),
    enabled: Boolean(ws && commit),
    staleTime: 0,
    refetchOnMount: 'always',
  });
};

/** Roll the workspace back to `commit` (`POST …/history/{commit}/rollback` with `{confirm: true}`). */
export const useRollback = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (commit: string) => client.rollback(ws, commit),
    onSuccess: () => {
      void qc.invalidateQueries({ queryKey: qk.ws(ws) });
      void qc.invalidateQueries({ queryKey: qk.workspaces() });
      void qc.invalidateQueries({ queryKey: qk.routing(ws) });
      void qc.invalidateQueries({ queryKey: qk.compute(ws) });
    },
  });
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

/** "Add budget and continue" (`POST …/budget/raise`): refreshes the budget, jobs and points it may resume. */
export const useRaiseBudget = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: RaiseBudgetRequest) => client.raiseBudget(ws, body),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.budget(ws) });
      void qc.invalidateQueries({ queryKey: qk.jobs(ws) });
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
    },
  });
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

/** One venue / tier profile with its sources, revision and uses. */
export const useVenueProfile = (ws: WorkspaceId, id: string | null, layer?: ProfileLayer) => {
  const client = useClient();
  const { locale } = useIntl();
  return useQuery({
    queryKey: [...qk.venues(ws), 'profile', id, layer ?? '', locale] as const,
    queryFn: () => client.getVenueProfile(id!, { workspace: ws, layer, locale }),
    enabled: id !== null,
    refetchOnWindowFocus: false,
  });
};

/** After a profile file changed: the lists, and the verdicts that may now be outdated. */
export const useProfilesChanged = (ws: WorkspaceId) => {
  const qc = useQueryClient();
  return () =>
    Promise.all([
      qc.invalidateQueries({ queryKey: qk.venues(ws) }),
      qc.invalidateQueries({ queryKey: qk.points(ws) }),
      qc.invalidateQueries({ queryKey: qk.summary(ws) }),
    ]);
};

/** Ranking lists the user imported or downloaded (JCR, CAS, CCF, DOAJ …); labels in the UI language. */
export const useRankLists = () => {
  const client = useClient();
  const { locale } = useIntl();
  return useQuery({ queryKey: qk.rankLists(locale), queryFn: () => client.listRankLists(locale) });
};

/** After a list changed: the lists and every view of the venue profiles (imported ranks, systems). */
const useRankListsChanged = (ws: WorkspaceId) => {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: qk.rankLists() });
    void qc.invalidateQueries({ queryKey: qk.venues(ws) });
  };
};

/** Import a CSV ranking list (an upload) and record it in this workspace (`venue.imported`). */
export const useImportRankList = (ws: WorkspaceId) => {
  const client = useClient();
  const { locale } = useIntl();
  const changed = useRankListsChanged(ws);
  return useMutation({
    mutationFn: (body: ImportRankListRequest) => client.importRankList({ ...body, workspace: ws }, locale),
    onSettled: changed,
  });
};

export const useRemoveRankList = (ws: WorkspaceId) => {
  const client = useClient();
  const { locale } = useIntl();
  const changed = useRankListsChanged(ws);
  return useMutation({ mutationFn: (key: string) => client.removeRankList(key, locale), onSettled: changed });
};

/** Explicit download of an open list (`ccf` / `doaj`); refused when the project's literature access is off. */
export const useDownloadRankList = (ws: WorkspaceId) => {
  const client = useClient();
  const { locale } = useIntl();
  const changed = useRankListsChanged(ws);
  return useMutation({
    mutationFn: (which: 'ccf' | 'doaj') => client.downloadRankList(which, ws, locale),
    onSettled: changed,
  });
};

/** Import the official CCF list from a PDF the user saved from the CCF site (read on this machine;
 * works without network for the list itself). */
export const useImportCcfFile = (ws: WorkspaceId) => {
  const client = useClient();
  const { locale } = useIntl();
  const changed = useRankListsChanged(ws);
  return useMutation({
    mutationFn: (contentBase64: string) => client.importCcfFile(contentBase64, ws, locale),
    onSettled: changed,
  });
};

/** App-level settings (`~/.orange/config.toml`, without secrets). */
export const useAppConfig = () => {
  const client = useClient();
  return useQuery({ queryKey: qk.appConfig(), queryFn: () => client.getAppConfig() });
};

/** Installed version, `[updates]` settings and the last check's result (`GET /updates`; no network). */
export const useUpdates = () => {
  const client = useClient();
  return useQuery({ queryKey: qk.updates(), queryFn: () => client.getUpdates(), staleTime: 10 * 60_000 });
};

/** "Check now": the server reads the release list (it never installs; `orange self update` does). */
export const useCheckUpdates = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => client.checkUpdates(),
    onSuccess: (info) => qc.setQueryData(qk.updates(), info),
    // a failed check is recorded by the server: show it
    onError: () => void qc.invalidateQueries({ queryKey: qk.updates() }),
  });
};

export const useRouting = (ws?: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.routing(ws), queryFn: () => client.getRouting(ws) });
};

export const useModels = () => {
  const client = useClient();
  return useQuery({ queryKey: qk.models(), queryFn: () => client.listModels(), staleTime: 10 * 60_000 });
};

/** Client-side model row in the provider-models cache: `price_pending` marks a model whose custom
 * price was just cleared until the follow-up GET replaces it with the server's fallback price. */
export type CachedProviderModel = ProviderModel & { price_pending?: boolean };
export type CachedProviderModels = Omit<ProviderModels, 'items'> & { items: CachedProviderModel[] };

/**
 * TanStack Query v5 listens to `visibilitychange`, not `window` `focus`, so returning to a window
 * that stayed visible side-by-side does not trigger `refetchOnWindowFocus`. Attached only to the
 * five queries configured with `refetchOnWindowFocus: 'always'`.
 */
function useRefetchOnFocus(refetch: (options?: { cancelRefetch?: boolean }) => Promise<unknown>, enabled = true) {
  const refetchRef = useRef(refetch);
  refetchRef.current = refetch;
  useEffect(() => {
    if (!enabled) return;
    const onFocus = () => {
      void refetchRef.current({ cancelRefetch: false });
    };
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, [enabled]);
}

export const useProviders = () => {
  const client = useClient();
  const query = useQuery({
    queryKey: qk.providers(),
    queryFn: () => client.listProviders(),
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
  });
  useRefetchOnFocus(query.refetch);
  return query;
};

/** Cached models of a configured provider (`refresh=false`: never touches the network). */
export const useProviderModels = (pid: string, enabled = true) => {
  const client = useClient();
  const isEnabled = enabled && Boolean(pid);
  const query = useQuery<CachedProviderModels>({
    queryKey: qk.providerModels(pid),
    queryFn: () => client.getProviderModels(pid, false),
    enabled: isEnabled,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
  });
  useRefetchOnFocus(query.refetch, isEnabled);
  return query;
};

/** Roles (app + project) that reference a provider, checked before deleting it. */
export const useProviderUsage = (pid: string | null, ws?: WorkspaceId) => {
  const client = useClient();
  return useQuery({
    queryKey: qk.providerUsage(pid ?? '', ws),
    queryFn: () => client.getProviderUsage(pid!, ws || undefined),
    enabled: Boolean(pid),
    staleTime: 0,
  });
};

/** Everything that can contact something outside this computer (plan §5.18). */
export const useDataFlow = (ws?: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.dataflow(ws), queryFn: () => client.getDataFlow(ws) });
};

export const useCrashReports = () => {
  const client = useClient();
  return useQuery({ queryKey: qk.crashReports(), queryFn: () => client.listCrashReports() });
};

export const useCrashReport = (id: string | null) => {
  const client = useClient();
  return useQuery({ queryKey: qk.crashReport(id ?? ''), queryFn: () => client.getCrashReport(id!), enabled: Boolean(id) });
};

/** The chat agent's permissions (plan D1′); with `ws` the project's overrides are included. */
export const usePermissions = (ws?: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.permissions(ws), queryFn: () => client.getPermissions(ws) });
};

/** Non-model APIs with today's usage and rate-limit status (refreshed every 30 s while shown). */
export const useApis = () => {
  const client = useClient();
  return useQuery({ queryKey: qk.apis(), queryFn: () => client.listApis(), refetchInterval: (q) => pollAfter(30_000, q) });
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

// -- paper projects (docs/dev/WRITING.md) -------------------------------------------------------

export const usePapers = (ws: WorkspaceId, all = false) => {
  const client = useClient();
  const query = useQuery({
    queryKey: qk.paperList(ws, all),
    queryFn: () => client.listPapers(ws, all),
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
  });
  useRefetchOnFocus(query.refetch);
  return query;
};

export const usePaper = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const query = useQuery({
    queryKey: qk.paper(ws, pid),
    queryFn: () => client.getPaper(ws, pid),
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
  });
  useRefetchOnFocus(query.refetch);
  return query;
};

/** Failing gates of the submittable state (the server runs the checks; read-only). */
export const usePaperGates = (ws: WorkspaceId, pid: string, enabled = true) => {
  const client = useClient();
  const query = useQuery({
    queryKey: qk.paperPart(ws, pid, 'gates'),
    queryFn: () => client.getPaperGates(ws, pid),
    enabled,
    refetchOnMount: 'always',
    refetchOnWindowFocus: 'always',
  });
  useRefetchOnFocus(query.refetch, enabled);
  return query;
};

export const usePaperOutline = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  return useQuery({ queryKey: qk.paperPart(ws, pid, 'outline'), queryFn: () => client.getPaperOutline(ws, pid) });
};

export const usePaperSections = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  return useQuery({ queryKey: qk.paperPart(ws, pid, 'sections'), queryFn: () => client.listPaperSections(ws, pid) });
};

export const usePaperSection = (ws: WorkspaceId, pid: string, name: string, enabled: boolean) => {
  const client = useClient();
  return useQuery({
    queryKey: qk.paperPart(ws, pid, 'section', name),
    queryFn: () => client.getPaperSection(ws, pid, name),
    enabled,
  });
};

export const usePaperAiUse = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  return useQuery({ queryKey: qk.paperPart(ws, pid, 'ai-use'), queryFn: () => client.getPaperAiUse(ws, pid) });
};

export const usePaperBuildLog = (ws: WorkspaceId, pid: string, enabled: boolean) => {
  const client = useClient();
  return useQuery({ queryKey: qk.paperPart(ws, pid, 'build-log'), queryFn: () => client.getPaperBuildLog(ws, pid), enabled });
};

export const useReferenceProposals = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  return useQuery({ queryKey: qk.paperPart(ws, pid, 'references'), queryFn: () => client.listReferenceProposals(ws, pid) });
};

export const usePaperReviews = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  return useQuery({ queryKey: qk.paperPart(ws, pid, 'reviews'), queryFn: () => client.listPaperReviews(ws, pid) });
};

export const usePaperReview = (ws: WorkspaceId, pid: string, round: number, enabled: boolean) => {
  const client = useClient();
  return useQuery({ queryKey: qk.paperPart(ws, pid, 'review', round), queryFn: () => client.getPaperReview(ws, pid, round), enabled });
};

export const usePaperCiteSupport = (ws: WorkspaceId, pid: string, refresh = false) => {
  const client = useClient();
  return useQuery({
    queryKey: qk.paperPart(ws, pid, 'cite-support', refresh ? 'refresh' : 'cached'),
    queryFn: () => client.getPaperCiteSupport(ws, pid, refresh ? { refresh: true } : undefined),
  });
};

/** After any paper mutation: the paper pages and the summary (jobs when one was started). */
function usePaperSettled(ws: WorkspaceId) {
  const qc = useQueryClient();
  return (jobs = false) => {
    void qc.invalidateQueries({ queryKey: qk.papers(ws) });
    void qc.invalidateQueries({ queryKey: qk.summary(ws) });
    if (jobs) void qc.invalidateQueries({ queryKey: qk.jobs(ws) });
  };
}

export const useCreatePaper = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  const settled = usePaperSettled(ws);
  return useMutation({
    mutationFn: (body: CreatePaperRequest) => client.createPaper(ws, body),
    onSuccess: (paper) => qc.setQueryData(qk.paper(ws, paper.id), paper),
    onSettled: () => settled(),
  });
};

export const useMarkPaper = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const qc = useQueryClient();
  const settled = usePaperSettled(ws);
  return useMutation({
    mutationFn: (body: MarkPaperRequest) => client.markPaper(ws, pid, body),
    onSuccess: (paper) => qc.setQueryData(qk.paper(ws, paper.id), paper),
    onSettled: () => settled(true),
  });
};

/** LaTeX templates, the official ones of `venue` first. */
export const usePaperTemplates = (ws: WorkspaceId, venue: string, language: string) => {
  const client = useClient();
  return useQuery({
    queryKey: [...qk.papers(ws), 'templates', venue, language] as const,
    queryFn: () => client.listPaperTemplates(ws, { venue: venue || undefined, language }),
  });
};

/** A template with the report about it (`null`: none is shown). */
export const usePaperTemplate = (ws: WorkspaceId, template: string | null) => {
  const client = useClient();
  return useQuery({
    queryKey: [...qk.papers(ws), 'template', template] as const,
    queryFn: () => client.getPaperTemplate(ws, template!),
    enabled: template !== null,
  });
};

/** Add, try again or delete one of the user's own templates: there is no event, so what shows them is asked for again. */
export const useChangeTemplates = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  const settled = usePaperSettled(ws);
  const show = (found: PaperTemplateDetail) => qc.setQueryData([...qk.papers(ws), 'template', found.template.id], found);
  const add = useMutation({
    mutationFn: (body: AddPaperTemplateRequest) => client.addPaperTemplate(ws, body),
    onSuccess: show,
    onSettled: () => settled(),
  });
  const tryAgain = useMutation({
    mutationFn: (template: string) => client.tryPaperTemplate(ws, template),
    onSuccess: show,
    onSettled: () => settled(),
  });
  const remove = useMutation({ mutationFn: (template: string) => client.deletePaperTemplate(ws, template), onSettled: () => settled() });
  return { add, tryAgain, remove };
};

/** What the format dialog saves: the changed settings of the paper, and whose official template one is. */
export interface SetPaperFormat {
  changes?: PaperFormatRequest;
  link?: { template: string; venues: string[] };
}

export const useSetPaperFormat = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const qc = useQueryClient();
  const settled = usePaperSettled(ws);
  return useMutation({
    mutationFn: async ({ changes, link }: SetPaperFormat) => {
      if (changes) qc.setQueryData(qk.paper(ws, pid), await client.setPaperFormat(ws, pid, changes));
      if (link) await client.setTemplateVenues(ws, link.template, link.venues);
    },
    onSettled: () => settled(),
  });
};

export const useAcceptPaperFormat = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const qc = useQueryClient();
  const settled = usePaperSettled(ws);
  return useMutation({
    mutationFn: (body: AcceptPaperFormatRequest) => client.acceptPaperFormat(ws, pid, body),
    onSuccess: (paper) => qc.setQueryData(qk.paper(ws, pid), paper),
    onSettled: () => settled(),
  });
};

export const useBuildPaper = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const settled = usePaperSettled(ws);
  return useMutation({ mutationFn: () => client.buildPaper(ws, pid), onSettled: () => settled() });
};

export const useExportPaperWord = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const settled = usePaperSettled(ws);
  return useMutation({
    mutationFn: (body: ExportPaperWordRequest) => client.exportPaperWord(ws, pid, body),
    onSettled: () => settled(),
  });
};

export const useLintPaper = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  return useMutation({ mutationFn: () => client.lintPaperNumbers(ws, pid) });
};

export const useCiteCheckPaper = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => client.citeCheckPaper(ws, pid),
    // the retraction re-check made first may have changed library entries
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.references(ws) }),
  });
};

export const useStartPaperWriting = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  const settled = usePaperSettled(ws);
  return useMutation({
    mutationFn: (v: { pid: string; body?: WritePaperRequest }) => client.startPaperWriting(ws, v.pid, v.body ?? {}),
    onSuccess: (job) => qc.setQueryData(qk.job(ws, job.id), job),
    onSettled: () => settled(true),
  });
};

export const useStartPaperReview = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const qc = useQueryClient();
  const settled = usePaperSettled(ws);
  return useMutation({
    mutationFn: (body: ReviewPaperRequest) => client.startPaperReview(ws, pid, body),
    onSuccess: (job) => qc.setQueryData(qk.job(ws, job.id), job),
    onSettled: () => settled(true),
  });
};

export const useStartPaperCiteSupport = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const qc = useQueryClient();
  const settled = usePaperSettled(ws);
  return useMutation({
    mutationFn: (body: CiteSupportPaperRequest) => client.startPaperCiteSupport(ws, pid, body),
    onSuccess: (job) => qc.setQueryData(qk.job(ws, job.id), job),
    onSettled: () => settled(true),
  });
};

export const usePaperOutlineAction = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const qc = useQueryClient();
  const settled = usePaperSettled(ws);
  return useMutation({
    mutationFn: (body: OutlineActionRequest) => client.paperOutlineAction(ws, pid, body),
    onSuccess: (view) => qc.setQueryData(qk.paperPart(ws, pid, 'outline'), view),
    onSettled: () => {
      settled(true);
      void qc.invalidateQueries({ queryKey: qk.questions(ws) });
    },
  });
};

/** The user's own edit of outline.md before confirming it (`sha256` of the text it was based on). */
export const useSavePaperOutline = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: { markdown: string; sha256: string }) => client.savePaperOutline(ws, pid, body),
    onSuccess: (view) => qc.setQueryData(qk.paperPart(ws, pid, 'outline'), view),
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.papers(ws) }),
  });
};

export const useReferenceDecision = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const settled = usePaperSettled(ws);
  return useMutation({
    mutationFn: async (v: { rid: string; accept: boolean; candidate?: number }): Promise<{ proposal: string; citekey?: string }> =>
      v.accept ? client.acceptReference(ws, pid, v.rid, v.candidate ?? 1) : client.dismissReference(ws, pid, v.rid),
    onSettled: () => settled(),
  });
};

export const useAcceptPaperReview = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const qc = useQueryClient();
  const settled = usePaperSettled(ws);
  return useMutation({
    mutationFn: (body: AcceptReviewRequest) => client.acceptPaperReview(ws, pid, body),
    onSuccess: (res) => {
      const { gates, ...paper } = res;
      qc.setQueryData(qk.paper(ws, pid), paper);
      qc.setQueryData(qk.paperPart(ws, pid, 'gates'), gates);
    },
    onSettled: () => settled(),
  });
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
      /** `verify`: depth of the verification job (default: the project's `verify_depth`). */
      depth?: ExploreDepth;
    }) => {
      const updated = await client.pointAction(ws, v.point.id, v.action, { revision: v.point.revision, ...v.extra });
      // `verify` only queues the point; like `orange point verify`, start a verification job unless
      // an exploration (which verifies queued points itself) or a verification of this point runs.
      if (v.action === 'verify' && updated && updated.status === 'queued') await startVerification(client, ws, updated.id, v.depth);
      return updated;
    },
    onSuccess: (updated, v) => {
      if (updated) qc.setQueryData(qk.point(ws, updated.id), updated);
      // purge answers 204: the point is gone, and its plan with it
      if (v.action === 'purge') for (const queryKey of [qk.point(ws, v.point.id), qk.plan(ws, v.point.id)]) qc.removeQueries({ queryKey });
    },
    onSettled: (_data, _err, v) => {
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
      void qc.invalidateQueries({ queryKey: qk.plans(ws) });
      void qc.invalidateQueries({ queryKey: qk.judgement(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
      if (v.action === 'verify') void qc.invalidateQueries({ queryKey: qk.jobs(ws) });
    },
  });
};

/** Job states in which an exploration verifies queued points by itself. */
const EXPLORING: readonly JobState[] = ['pending', 'running', 'waiting_input'];

async function startVerification(client: OrangeClient, ws: WorkspaceId, pid: string, depth?: ExploreDepth): Promise<void> {
  const jobs = await client.listJobs(ws);
  const busy = jobs.some(
    (j) =>
      (j.kind === 'explore' && EXPLORING.includes(j.state)) ||
      (j.kind === 'verify' &&
        ACTIVE_JOB_STATES.includes(j.state) &&
        Array.isArray(j.params?.point_ids) &&
        (j.params.point_ids as unknown[]).includes(pid)),
  );
  if (!busy) await client.batchVerify(ws, [pid], depth);
}

/**
 * Revise an eligible agent point once from its stored reasoning defects and verify the revised
 * card again (`POST …/points:verify {ids, depth, revise: true}` — the same job as
 * `orange point verify <pid> --revise`).
 */
export const useRevisePoint = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { point: Pick<ResearchPoint, 'id'>; depth: Extract<ExploreDepth, 'standard' | 'deep'> }) =>
      client.batchVerify(ws, [v.point.id], v.depth, true),
    onSuccess: (job, v) => {
      qc.setQueryData(qk.job(ws, job.id), job);
      qc.setQueryData<ResearchPoint>(qk.point(ws, v.point.id), (cur) =>
        cur ? { ...cur, status: cur.status === 'verifying' ? 'verifying' : 'queued', can_revise: false } : cur,
      );
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
      void qc.invalidateQueries({ queryKey: qk.jobs(ws) });
    },
  });
};

/** What a batch verification did (see {@link useBatchVerify}). */
export interface BatchVerifyResult {
  /** The verification job started for the queued points; null when none was needed. */
  job: Job | null;
  /** An active exploration that verifies the queued points itself (then no job is started). */
  exploration: string | null;
  /** Points now waiting for (or already in) a verification. */
  queued: string[];
  /** Points the server refused to queue, with the error (its reason is shown per point). */
  refused: { id: string; error: unknown }[];
}

/**
 * Verify several points like `orange point verify P1 P2 …`: queue each (`verify` action — refusals are
 * collected per point), then start ONE verification job (`POST …/points:verify`, at `depth`) for the
 * queued points no live job holds yet, unless an exploration is active: it verifies queued points
 * itself.
 */
export const useBatchVerify = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { points: Pick<ResearchPoint, 'id' | 'revision'>[]; depth?: ExploreDepth }): Promise<BatchVerifyResult> => {
      const queued: string[] = [];
      const refused: BatchVerifyResult['refused'] = [];
      for (const p of v.points) {
        try {
          const updated = await client.pointAction(ws, p.id, 'verify', { revision: p.revision });
          if (updated) qc.setQueryData(qk.point(ws, updated.id), updated);
          queued.push(p.id);
        } catch (error) {
          refused.push({ id: p.id, error });
        }
      }
      const jobs = queued.length ? await client.listJobs(ws) : [];
      const exploration = jobs.find((j) => j.kind === 'explore' && EXPLORING.includes(j.state)) ?? null;
      const held = new Set(
        jobs
          .filter((j) => j.kind === 'verify' && ACTIVE_JOB_STATES.includes(j.state) && Array.isArray(j.params?.point_ids))
          .flatMap((j) => j.params.point_ids as string[]),
      );
      const waiting = queued.filter((id) => !held.has(id));
      const job = exploration === null && waiting.length > 0 ? await client.batchVerify(ws, waiting, v.depth) : null;
      return { job, exploration: exploration?.id ?? null, queued, refused };
    },
    onSuccess: (result) => {
      if (result.job) qc.setQueryData(qk.job(ws, result.job.id), result.job);
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
      void qc.invalidateQueries({ queryKey: qk.jobs(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
    },
  });
};

/** What the archive dialog sends: the user's sentence and "never suggest again". */
export type ArchiveChoice = Pick<PointActionRequest, 'reason' | 'negative_memory'>;

/** Archive several points one after the other: which could not be archived, and whether all others are never suggested again. */
export const useBatchArchive = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { points: Pick<ResearchPoint, 'id' | 'revision'>[]; choice: ArchiveChoice }) => {
      const failed: string[] = [];
      let blocked = true;
      for (const p of v.points) {
        try {
          const archived = await client.pointAction(ws, p.id, 'archive', { revision: p.revision, ...v.choice });
          blocked &&= Boolean(archived?.negative_memory);
        } catch {
          failed.push(p.id);
        }
      }
      return { failed, blocked };
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
      void qc.invalidateQueries({ queryKey: qk.judgement(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
    },
  });
};

/** What an exploration started now tells the explorers about the user's opinions. Always read anew: it is
 * shown because it is about to be sent. */
export const useJudgement = (ws: WorkspaceId, enabled = true) => {
  const client = useClient();
  return useQuery({ queryKey: qk.judgement(ws), queryFn: () => client.getJudgement(ws), staleTime: 0, enabled });
};

/** Do not pass on what the user wrote about these research points, or pass it on again. */
export const useWithholdNotes = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { ids: string[]; withheld: boolean }) => client.withholdNotes(ws, v.ids, v.withheld),
    onSuccess: (view) => qc.setQueryData(qk.judgement(ws), view),
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.points(ws) }),
  });
};

/** Whose the opinions from before an import are. */
export const useClaimJudgement = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (mine: boolean) => client.claimJudgement(ws, mine),
    onSuccess: (view) => qc.setQueryData(qk.judgement(ws), view),
  });
};

/** The next research point to rate blind. Read when a page that shows it opens, and again only on request. */
export const useNextRating = (ws: WorkspaceId, enabled = true) => {
  const client = useClient();
  return useQuery({
    queryKey: qk.nextRating(ws),
    queryFn: () => client.getNextRating(ws),
    enabled,
    staleTime: 0,
    refetchOnReconnect: false,
  });
};

/** Skip one research point for good, or the rest of the set. */
export const useSkipRating = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: SkipRatingRequest) => client.skipRating(ws, body),
    onSuccess: (next) => qc.setQueryData(qk.nextRating(ws), next),
  });
};

/** Save the user's answer about a research point; the result has Orange's view. */
export const useRatePoint = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: ({ pid, ...body }: RateRequest & { pid: string }) => client.ratePoint(ws, pid, body),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
      void qc.invalidateQueries({ queryKey: qk.judgement(ws) });
    },
  });
};

/** Settle a score the judges disagreed on (`POST …/points/{pid}/scores/{dim}/review`). */
export const useReviewScore = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { point: Pick<ResearchPoint, 'id' | 'revision'>; dimension: ScoreDimension; value?: number; note: string }) =>
      client.reviewScore(ws, v.point.id, v.dimension, {
        revision: v.point.revision,
        note: v.note,
        ...(v.value === undefined ? {} : { value: v.value }),
      }),
    onSuccess: (updated) => qc.setQueryData(qk.point(ws, updated.id), updated),
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.points(ws) }),
  });
};

export const useMarkFix = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { point: Pick<ResearchPoint, 'id' | 'revision'>; defectId: string; done: boolean }) =>
      client.markFix(ws, v.point.id, v.defectId, { done: v.done, revision: v.point.revision }),
    onSuccess: (updated) => qc.setQueryData(qk.point(ws, updated.id), updated),
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.points(ws) }),
  });
};

export const usePreviewEvidence = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  return useMutation({
    // the answer stays tied to the request and to the card and plan it was made for: only that may be recorded
    mutationFn: async (request: EvidenceRequest) => {
      const result = await client.previewEvidence(ws, pid, request);
      return { request, revision: result.revision, plan_seq: result.plan_seq, result };
    },
  });
};

export const useRecordEvidence = (ws: WorkspaceId, pid: string) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: EvidenceRequest) => client.recordEvidence(ws, pid, body),
    onSuccess: ({ point }) => {
      qc.setQueryData(qk.point(ws, point.id), point);
      // what was said since belongs to the record that this one replaces
      qc.setQueryData<PlanPage>(qk.planView(ws, point.id), (view) => view && { ...view, evidence_since: [] });
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
      void qc.invalidateQueries({ queryKey: qk.jobs(ws) });
    },
  });
};

/** The ledger entries of a point's runs (metric names for the evidence dialog). */
export const usePointLedger = (ws: WorkspaceId, point: string, enabled = true) => useWholeLedger(ws, { point }, enabled);

/** The ledger values that a chart or table can use. */
export const useCitableLedger = (ws: WorkspaceId, enabled: boolean) => useWholeLedger(ws, { citable: true }, enabled);

const useWholeLedger = (ws: WorkspaceId, query: LedgerQuery, enabled: boolean) => {
  const client = useClient();
  return useQuery({
    queryKey: [...qk.runs(ws), 'ledger', query],
    queryFn: async () => {
      const items: LedgerItem[] = [];
      for (;;) {
        const page = await client.listLedger(ws, { ...query, limit: 2000, offset: items.length });
        items.push(...page.items);
        if (!page.items.length || items.length >= page.total) return { items, total: page.total };
      }
    },
    enabled,
  });
};

/** What a venue assessment would do (`dry_run`): points, skipped ones, each point's targets. */
export const useAssessPlan = (ws: WorkspaceId, ids: string[], targets: string[] | undefined, enabled: boolean) => {
  const client = useClient();
  return useQuery({
    queryKey: ['ws', ws, 'assess-plan', ids, targets ?? 'default'],
    queryFn: () => client.assessPlan(ws, ids, targets),
    enabled: enabled && ids.length > 0,
    staleTime: 0,
  });
};

/** Start the fine venue assessment job (plan D11a: the judge panel joins the venue assessor). */
export const useAssess = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { ids: string[]; targets?: string[] }) =>
      client.assessPoints(ws, { ids: v.ids, ...(v.targets ? { targets: v.targets } : {}) }),
    onSuccess: (job) => qc.setQueryData(qk.job(ws, job.id), job),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.jobs(ws) });
    },
  });
};

/** What a re-score would do and cost (`dry_run`); nothing starts. */
export const useRescorePlan = (ws: WorkspaceId, ids: string[] | undefined, enabled: boolean) => {
  const client = useClient();
  return useQuery({
    queryKey: ['ws', ws, 'rescore-plan', ids ?? 'all'],
    queryFn: () => client.rescorePlan(ws, ids),
    enabled,
    staleTime: 0,
  });
};

/** Start the re-scoring job (plan §5.20). */
export const useRescore = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (ids: string[]) => client.rescorePoints(ws, { ids }),
    onSuccess: (job) => qc.setQueryData(qk.job(ws, job.id), job),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.jobs(ws) });
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
    },
  });
};

/** What the add dialog submits: the point, and the PDF files picked in the browser. */
export type AddPointInput = AddPointRequest & { files?: readonly File[] };

/**
 * Add a point. The picked PDFs are read and uploaded one per request first (`POST …/points:pdf`), so no
 * request body carries more than one PDF (the server caps bodies at 16 MiB), then the point is posted
 * with the stored PDFs. Everything runs inside the mutation: it is pending from the first click.
 */
export const useAddPoint = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({ files = [], ...body }: AddPointInput) => {
      const stored: PdfUpload[] = [];
      for (const file of files) {
        const up = await client.uploadPointPdf(ws, { name: file.name, content_base64: await readAsBase64(file) });
        stored.push({ name: up.name, stored: { path: up.path, sha256: up.sha256 } });
      }
      const pdfs = [...(body.pdfs ?? []), ...stored];
      return client.addPoint(ws, { ...body, pdfs: pdfs.length ? pdfs : undefined });
    },
    onSuccess: (p) => qc.setQueryData(qk.point(ws, p.id), p),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
    },
  });
};

/**
 * The `draft` job of a point, polled while it runs; when it ends the point is loaded again (its card
 * was filled, or it now waits for an answer).
 */
export const useDraftJob = (ws: WorkspaceId, jid: string | undefined, pid: string) => {
  const client = useClient();
  const qc = useQueryClient();
  return useQuery({
    queryKey: qk.job(ws, jid ?? ''),
    queryFn: async () => {
      const job = await client.getJob(ws, jid!);
      if (!ACTIVE_JOB_STATES.includes(job.state)) void qc.invalidateQueries({ queryKey: qk.point(ws, pid) });
      return job;
    },
    enabled: Boolean(jid),
    refetchInterval: (q) => (q.state.data && ACTIVE_JOB_STATES.includes(q.state.data.state) ? pollAfter(2000, q) : false),
  });
};

/** Edit card fields with the revision the form was opened on (409 `conflict` when it changed). */
export const useEditPoint = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { pid: string; revision: number; patch: PointPatch }) => client.editPoint(ws, v.pid, v.revision, v.patch),
    onSuccess: (p) => qc.setQueryData(qk.point(ws, p.id), p),
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.points(ws) }),
  });
};

/** Import the user's edits of `point.md`. */
export const useSyncPoint = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (pid: string) => client.syncPoint(ws, pid),
    onSuccess: (res) => qc.setQueryData(qk.point(ws, res.point.id), res.point),
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.points(ws) }),
  });
};

/** Confirm card drafts (each with its revision); refusals are returned, not thrown. */
export const useConfirmPoints = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async (v: { points: Pick<ResearchPoint, 'id' | 'revision'>[]; patch?: PointPatch }) => {
      const confirmed: ResearchPoint[] = [];
      const refused: { id: string; error: unknown }[] = [];
      for (const point of v.points) {
        try {
          confirmed.push(await client.confirmPoint(ws, point.id, { revision: point.revision, patch: v.patch }));
        } catch (error) {
          if (v.points.length === 1) throw error;
          refused.push({ id: point.id, error });
        }
      }
      return { confirmed, refused };
    },
    onSuccess: (res) => {
      for (const p of res.confirmed) qc.setQueryData(qk.point(ws, p.id), p);
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
      void qc.invalidateQueries({ queryKey: qk.questions(ws) });
      void qc.invalidateQueries({ queryKey: qk.jobs(ws) });
    },
  });
};

/** Start a `draft` job importing research ideas from notes / a PDF (plan §5.2.1). */
export const useImportPoints = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    /** `file`: read here (inside the mutation, so it is pending from the first click) and sent as base64. */
    mutationFn: async ({ file, ...body }: ImportPointsRequest & { file?: File }) =>
      client.importPoints(ws, file ? { ...body, name: file.name, content_base64: await readAsBase64(file) } : body),
    onSuccess: (job) => qc.setQueryData(qk.job(ws, job.id), job),
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.jobs(ws) }),
  });
};

/** Draft a point's card again (a new `draft` job, e.g. after the drafting failed). */
export const useRedraftPoint = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (pid: string) => client.startJob(ws, { kind: 'draft', params: { point_ids: [pid] } }),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.jobs(ws) });
      void qc.invalidateQueries({ queryKey: qk.points(ws) });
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
      void qc.invalidateQueries({ queryKey: qk.judgement(ws) });
      void qc.invalidateQueries({ queryKey: qk.budget(ws) });
      void qc.invalidateQueries({ queryKey: qk.summary(ws) });
      // targets and the evaluation basis change what GET …/venues returns
      void qc.invalidateQueries({ queryKey: qk.venues(ws) });
      // privacy modes and permission overrides
      void qc.invalidateQueries({ queryKey: qk.dataflow(ws) });
      void qc.invalidateQueries({ queryKey: qk.permissions(ws) });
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
      // `[updates]` (channel, reminders) shapes GET /updates
      void qc.invalidateQueries({ queryKey: qk.updates() });
      void qc.invalidateQueries({ queryKey: ['dataflow'] });
      void qc.invalidateQueries({ queryKey: ['permissions'] });
      void qc.invalidateQueries({ queryKey: qk.crashReports() });
    },
  });
};

export const usePutRouting = (ws?: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (body: PutRoutingRequest) => client.putRouting(body),
    onSuccess: (routing) => qc.setQueryData(qk.routing(ws), routing),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ['routing'] });
      // the models per role are the data-flow report's main content
      void qc.invalidateQueries({ queryKey: ['dataflow'] });
      void qc.invalidateQueries({ queryKey: ['provider-usage'] });
    },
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
      void qc.invalidateQueries({ queryKey: ['dataflow'] });
      void qc.invalidateQueries({ queryKey: qk.providerModels() });
    },
  });
};

export const useEditProvider = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { id: string; body: EditProviderRequest }) => client.editProvider(v.id, v.body),
    onSuccess: (updated, v) => {
      qc.setQueryData<ProviderInfo[]>(qk.providers(), (list) =>
        list?.map((p) => (p.id === updated.id ? updated : p)),
      );
      qc.setQueryData<CachedProviderModels>(qk.providerModels(v.id), (prev) => {
        if (!prev) return prev;
        const prices = updated.model_prices ?? {};
        // a cleared model still carries the old amount until the list is loaded again
        const cleared = new Set(Object.keys(prev.model_prices ?? {}).filter((mid) => !(mid in prices)));
        return {
          ...prev,
          model_prices: prices,
          items: prev.items.map((m) => (cleared.has(m.model) ? { ...m, price_pending: true } : m)),
        };
      });
    },
    onSettled: (_data, _err, v) => {
      void qc.invalidateQueries({ queryKey: qk.providers() });
      void qc.invalidateQueries({ queryKey: ['routing'] });
      void qc.invalidateQueries({ queryKey: qk.models() });
      void qc.invalidateQueries({ queryKey: ['dataflow'] });
      void qc.invalidateQueries({ queryKey: qk.providerModels(v.id) });
    },
  });
};

export const useRemoveProvider = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => client.removeProvider(id),
    onSuccess: (_data, id) => {
      // Take the entry off the page first: a mounted one would ask for the deleted provider's models.
      qc.setQueryData<ProviderInfo[]>(qk.providers(), (list) => list?.filter((p) => p.id !== id));
    },
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.providers() });
      void qc.invalidateQueries({ queryKey: ['routing'] });
      void qc.invalidateQueries({ queryKey: qk.models() });
      void qc.invalidateQueries({ queryKey: ['dataflow'] });
      void qc.invalidateQueries({ queryKey: ['provider-usage'] });
    },
  });
};

export const useRefreshProviderModels = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (pid: string) => client.getProviderModels(pid, true),
    onSuccess: (data, pid) => {
      qc.setQueryData(qk.providerModels(pid), data);
      void qc.invalidateQueries({ queryKey: qk.models() });
      void qc.invalidateQueries({ queryKey: ['routing'] });
      void qc.invalidateQueries({ queryKey: qk.providers() });
    },
  });
};

export const useSetProviderKey = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    gcTime: 0,
    mutationFn: (v: { id: string; key: OneTimeSecret }) => client.setProviderKey(v.id, { api_key: v.key.take() ?? '' }),
    onSettled: (_data, _err, v) => {
      void qc.invalidateQueries({ queryKey: qk.providers() });
      void qc.invalidateQueries({ queryKey: ['routing'] });
      void qc.invalidateQueries({ queryKey: qk.models() });
      void qc.invalidateQueries({ queryKey: ['dataflow'] });
      void qc.invalidateQueries({ queryKey: qk.providerModels(v.id) });
    },
  });
};

export const useTestProvider = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: string | { id: string; body?: TestProviderRequest }) =>
      typeof v === 'string' ? client.testProvider(v) : client.testProvider(v.id, v.body ?? {}),
    onSuccess: (result, v) => {
      const pid = typeof v === 'string' ? v : v.id;
      const isModelProbe = typeof v !== 'string' && Boolean(v.body?.model);
      if (!isModelProbe && result.ok) {
        // A successful connection test caches the endpoint's model list on the server.
        void qc.invalidateQueries({ queryKey: qk.providerModels(pid) });
        void qc.invalidateQueries({ queryKey: qk.models() });
        void qc.invalidateQueries({ queryKey: ['routing'] });
      }
    },
  });
};

export const useSaveApi = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    gcTime: 0,
    mutationFn: (v: { body: Omit<SaveApiRequest, 'api_key'>; key?: OneTimeSecret }) =>
      client.saveApi({ ...v.body, api_key: v.key?.take() }),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.apis() });
      // enabled sources, helpers and the contact e-mail shape the data-flow report
      void qc.invalidateQueries({ queryKey: ['dataflow'] });
    },
  });
};

export const useSaveComputeBackend = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { id: string; body: SaveComputeBackendRequest }) => client.saveComputeBackend(v.id, v.body),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ['compute'] });
      void qc.invalidateQueries({ queryKey: ['dataflow'] }); // the compute group lists the SSH hosts
    },
  });
};

export const useRemoveComputeBackend = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (id: string) => client.removeComputeBackend(id),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: ['compute'] });
      void qc.invalidateQueries({ queryKey: ['dataflow'] });
    },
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
    onSettled: (_data, _err, v) => {
      void qc.invalidateQueries({ queryKey: qk.providers() });
      void qc.invalidateQueries({ queryKey: ['routing'] });
      void qc.invalidateQueries({ queryKey: qk.models() });
      void qc.invalidateQueries({ queryKey: ['dataflow'] });
      void qc.invalidateQueries({ queryKey: qk.providerModels(v.id) });
    },
  });
};

export const useSetProviderZeroDataRetention = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { id: string; zdr: boolean }) => client.setProviderZeroDataRetention(v.id, v.zdr),
    onSettled: () => {
      void qc.invalidateQueries({ queryKey: qk.providers() });
      void qc.invalidateQueries({ queryKey: ['routing'] });
      void qc.invalidateQueries({ queryKey: ['dataflow'] });
    },
  });
};

export const useClearCrashReports = () => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: () => client.clearCrashReports(),
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.crashReports() }),
  });
};

export const useTestApi = () => {
  const client = useClient();
  const qc = useQueryClient();
  // a test request counts as usage and updates the service's status
  return useMutation({ mutationFn: (aid: string) => client.testApi(aid), onSettled: () => void qc.invalidateQueries({ queryKey: qk.apis() }) });
};

// -- the reference library (docs/dev/REFERENCES.md) -----------------------------------------------

export const useReferences = (ws: WorkspaceId, status: ReferenceStatusFilter = 'all') => {
  const client = useClient();
  return useQuery({ queryKey: qk.referenceList(ws, status), queryFn: () => client.listReferences(ws, status) });
};

/** The parsed full text of one entry (plain text; fetched when the reader opens). */
export const useReferenceText = (ws: WorkspaceId, citekey: string | null) => {
  const client = useClient();
  return useQuery({
    queryKey: qk.referenceText(ws, citekey ?? ''),
    queryFn: () => client.readFulltext(ws, citekey ?? ''),
    enabled: citekey !== null,
  });
};

/** After a library change: the lists, and the papers (gates, cite-check views) that read the library. */
const useReferencesSettled = (ws: WorkspaceId) => {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: qk.references(ws) });
    void qc.invalidateQueries({ queryKey: qk.papers(ws) });
  };
};

export const useAddReference = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useReferencesSettled(ws);
  return useMutation({ mutationFn: (body: AddReferenceRequest) => client.addReference(ws, body), onSettled: settled });
};

export const useReferencesFromPoints = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useReferencesSettled(ws);
  return useMutation({ mutationFn: (points: string[]) => client.referencesFromPoints(ws, points), onSettled: settled });
};

export const useCheckRetractions = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useReferencesSettled(ws);
  return useMutation({ mutationFn: (body: CheckRetractionsRequest) => client.checkRetractions(ws, body), onSettled: settled });
};

export const usePreviewReferenceImport = (ws: WorkspaceId) => {
  const client = useClient();
  return useMutation({ mutationFn: (content_base64: string) => client.previewReferenceImport(ws, content_base64) });
};

export const useImportReferences = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useReferencesSettled(ws);
  return useMutation({
    mutationFn: (body: ImportReferencesRequest) => client.importReferences(ws, body),
    onSettled: settled,
  });
};

export const useVerifyReferences = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useReferencesSettled(ws);
  return useMutation({
    mutationFn: (citekeys: string[]) => client.verifyReferences(ws, citekeys),
    onSettled: settled,
  });
};

export const useConfirmReference = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useReferencesSettled(ws);
  return useMutation({
    mutationFn: (v: { citekey: string; note: string; revision?: number }) => client.confirmReference(ws, v.citekey, v.note, v.revision),
    onSettled: settled,
  });
};

export const useRemoveReference = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useReferencesSettled(ws);
  return useMutation({
    mutationFn: (v: { citekey: string; revision?: number }) => client.removeReference(ws, v.citekey, v.revision),
    onSettled: settled,
  });
};

export const useFetchFulltext = (ws: WorkspaceId) => {
  const client = useClient();
  const settled = useReferencesSettled(ws);
  return useMutation({
    mutationFn: (v: { citekey: string; body?: FetchFulltextRequest }) => client.fetchFulltext(ws, v.citekey, v.body ?? {}),
    onSettled: settled,
  });
};

// -- chat conversations (the server-held history; plan §6 M1) ----------------------------------

/** The workspace's conversations, newest first. */
export const useConversations = (ws: WorkspaceId, limit = 50) => {
  const client = useClient();
  return useQuery({
    queryKey: qk.conversations(ws),
    queryFn: () => client.listConversations(ws, limit),
    enabled: Boolean(ws),
  });
};

/** One conversation to reopen; `enabled` false for a fresh draft (nothing stored yet). */
export const useRenameConversation = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (v: { cid: string; body: RenameConversationRequest }) => client.renameConversation(ws, v.cid, v.body),
    onSettled: () => void qc.invalidateQueries({ queryKey: qk.conversations(ws) }),
  });
};

export const useDeleteConversation = (ws: WorkspaceId) => {
  const client = useClient();
  const qc = useQueryClient();
  return useMutation({
    mutationFn: (cid: string) => client.deleteConversation(ws, cid),
    onSettled: (_data, _error, cid) => {
      void qc.invalidateQueries({ queryKey: qk.conversations(ws) });
      qc.removeQueries({ queryKey: qk.conversation(ws, cid) });
    },
  });
};

// -- skills (layers, builtin overrides, update diffs, script consent; plan §5.8) ----------------

/** Effective skills; with `ws` the project layer is included. */
export const useSkills = (ws?: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.skills(ws), queryFn: () => client.listSkills(ws) });
};

/** The builtin copies whose builtin changed or was removed. */
export const useSkillOverrides = (ws?: WorkspaceId) => {
  const client = useClient();
  return useQuery({ queryKey: qk.skillOverrides(ws), queryFn: () => client.listSkillOverrides(ws) });
};

/** The two diffs of one builtin copy (opened on demand in a dialog). */
export const useSkillDiff = (ws: WorkspaceId | undefined, name: string | null, scope?: SkillScope) => {
  const client = useClient();
  return useQuery({
    queryKey: qk.skillDiff(ws, name ?? '', scope),
    queryFn: () => client.skillDiff(name!, scope, ws),
    enabled: Boolean(name),
    retry: false,
  });
};

/** The script files of one skill (opened on demand in the review dialog). */
export const useSkillScripts = (ws: WorkspaceId | undefined, name: string | null, scope?: SkillScope) => {
  const client = useClient();
  return useQuery({
    queryKey: qk.skillScripts(ws, name ?? '', scope),
    queryFn: () => client.skillScripts(name!, scope, ws),
    enabled: Boolean(name),
    retry: false,
  });
};

const useSkillsSettled = (ws?: WorkspaceId) => {
  const qc = useQueryClient();
  return () => {
    void qc.invalidateQueries({ queryKey: qk.skills(ws) });
    void qc.invalidateQueries({ queryKey: qk.skillOverrides(ws) });
    // an override / keep changes the diffs too
    void qc.invalidateQueries({ queryKey: ['skills', ws ?? 'app', 'diff'] });
  };
};

export const useOverrideSkill = (ws?: WorkspaceId) => {
  const client = useClient();
  const settled = useSkillsSettled(ws);
  return useMutation({
    mutationFn: (v: { name: string; body: OverrideSkillRequest }) => client.overrideSkill(v.name, v.body),
    onSettled: settled,
  });
};

export const useKeepSkill = (ws?: WorkspaceId) => {
  const client = useClient();
  const settled = useSkillsSettled(ws);
  return useMutation({
    mutationFn: (v: { name: string; body: KeepSkillRequest }) => client.keepSkill(v.name, v.body),
    onSettled: settled,
  });
};

export const useConfirmSkillScripts = (ws?: WorkspaceId) => {
  const client = useClient();
  const settled = useSkillsSettled(ws);
  return useMutation({
    mutationFn: (v: { name: string; body: ConfirmScriptsRequest }) => client.confirmSkillScripts(v.name, v.body),
    onSettled: settled,
  });
};

export const useRevokeSkillScripts = (ws?: WorkspaceId) => {
  const client = useClient();
  const settled = useSkillsSettled(ws);
  return useMutation({
    mutationFn: (v: { name: string; scope?: SkillScope }) => client.revokeSkillScripts(v.name, v.scope, ws),
    onSettled: settled,
  });
};
