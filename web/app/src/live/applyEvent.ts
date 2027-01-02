import type { QueryClient } from '@tanstack/react-query';
import type { Job, JobProgress, JobState, OrangeEvent, WorkspaceId, WorkspaceSummary } from '@orange/sdk';
import { qk } from '../api/keys';

const EMPTY_PROGRESS: JobProgress = {
  round: 0,
  max_rounds: 0,
  phase: '',
  agents: [],
  points_added: 0,
  points_dropped: 0,
  spent: 0,
  budget: null,
  open_questions: 0,
};

/** `job.progress` data is `{progress, state?}` or a bare (partial) progress object. */
export function readProgressEvent(data: unknown): { progress: Partial<JobProgress>; state?: JobState } {
  if (data && typeof data === 'object' && 'progress' in data) {
    const d = data as { progress?: Partial<JobProgress>; state?: JobState };
    return { progress: d.progress ?? {}, state: d.state };
  }
  return { progress: (data ?? {}) as Partial<JobProgress> };
}

export function mergeJobProgress(job: Job, update: { progress: Partial<JobProgress>; state?: JobState }): Job {
  return {
    ...job,
    state: update.state ?? job.state,
    progress: { ...EMPTY_PROGRESS, ...(job.progress ?? {}), ...update.progress },
  };
}

const JOB_LIFECYCLE_EVENTS: ReadonlySet<string> = new Set([
  'job.created',
  'job.state_changed',
  'job.completed',
  'job.finished',
  'job.failed',
  'job.cancelled',
]);

/** Remember job kinds seen on `job.created` per QueryClient before cache refetches land. */
const seenJobKinds = new WeakMap<QueryClient, Map<string, string>>();

function rememberJobKind(qc: QueryClient, ws: WorkspaceId, subject: string, kind: string): void {
  let kinds = seenJobKinds.get(qc);
  if (!kinds) {
    kinds = new Map();
    seenJobKinds.set(qc, kinds);
  }
  kinds.set(`${ws}\0${subject}`, kind);
}

/** Resolve a job's kind from the event payload, cached job/summary queries, or an earlier `job.created`. */
function resolveJobKind(qc: QueryClient, ws: WorkspaceId, subject: string | undefined, data: unknown): string | undefined {
  if (data && typeof data === 'object' && typeof (data as { kind?: unknown }).kind === 'string') {
    const d = data as { kind: string; display_id?: unknown };
    const id = subject ?? (typeof d.display_id === 'string' ? d.display_id : undefined);
    if (id) rememberJobKind(qc, ws, id, d.kind);
    return d.kind;
  }
  if (!subject) return undefined;
  const direct = qc.getQueryData<Job>(qk.job(ws, subject));
  if (direct?.kind) return direct.kind;
  for (const [, jobs] of qc.getQueriesData<Job[]>({ queryKey: [...qk.jobs(ws), 'list'] })) {
    const found = Array.isArray(jobs) ? jobs.find((j) => j.id === subject) : undefined;
    if (found?.kind) return found.kind;
  }
  const summary = qc.getQueryData<WorkspaceSummary>(qk.summary(ws));
  const running = Array.isArray(summary?.running_jobs) ? summary.running_jobs.find((j) => j.id === subject) : undefined;
  if (running?.kind) return running.kind;
  return seenJobKinds.get(qc)?.get(`${ws}\0${subject}`);
}

/**
 * Map a domain event to cache updates. Most events just invalidate the affected queries (only
 * mounted queries refetch); `job.progress` patches cached jobs in place because it is frequent.
 */
export function applyEvent(qc: QueryClient, ws: WorkspaceId, event: OrangeEvent): void {
  const [aggregate] = event.type.split('.');
  const subject = event.subject ?? undefined;
  const invalidate = (queryKey: readonly unknown[]) => void qc.invalidateQueries({ queryKey });

  switch (aggregate) {
    case 'point':
      invalidate(qk.points(ws));
      invalidate(qk.plans(ws)); // the card beside the plan, and whether the point is archived
      invalidate(qk.judgement(ws)); // archive reasons
      invalidate(qk.summary(ws));
      break;
    case 'plan':
      invalidate(qk.plans(ws));
      break;
    case 'venue':
      // Imported profiles / changed targets: names, priorities and verdict-derived columns.
      invalidate(qk.venues(ws));
      invalidate(qk.points(ws));
      invalidate(qk.plans(ws)); // what the target venue expects of evidence
      invalidate(qk.papers(ws)); // the page limit in the box Format
      invalidate(qk.summary(ws));
      invalidate(qk.config(ws));
      if (event.type === 'venue.imported') invalidate(qk.rankLists());
      break;
    case 'question':
    case 'assumption':
      invalidate(qk.questions(ws));
      invalidate(qk.summary(ws));
      invalidate(qk.points(ws)); // needs_input flags
      invalidate(qk.papers(ws)); // the outline view names the writing job's open question
      break;
    case 'paper':
      // paper.* (docs/dev/WRITING.md): status, outline, sections, builds, checks, AI use, references,
      // self-check rounds — the paper pages refetch what is mounted.
      invalidate(qk.papers(ws));
      invalidate(qk.references(ws)); // accepting a proposed reference adds a library entry
      break;
    case 'reference':
      // reference.* (docs/dev/REFERENCES.md): the library page, and the paper gates that read the library.
      invalidate(qk.references(ws));
      invalidate(qk.papers(ws));
      break;
    case 'job': {
      if (event.type === 'job.progress' && subject) {
        const update = readProgressEvent(event.data);
        // A refetch still in flight (e.g. started by the job.state_changed just before) was served
        // before this progress existed: when it lands it would overwrite the patch with older data,
        // and nothing corrects it while the job waits. Re-request after patching - invalidating
        // cancels the in-flight request first - so the fresh response includes this progress.
        const jobsInFlight = qc.isFetching({ queryKey: qk.jobs(ws) }) > 0;
        const summaryInFlight = qc.isFetching({ queryKey: qk.summary(ws) }) > 0;
        let known = false;
        qc.setQueryData<Job>(qk.job(ws, subject), (job) => {
          if (!job) return job;
          known = true;
          return mergeJobProgress(job, update);
        });
        qc.setQueriesData<Job[]>({ queryKey: [...qk.jobs(ws), 'list'] }, (jobs) => {
          if (!Array.isArray(jobs)) return jobs;
          return jobs.map((j) => {
            if (j.id !== subject) return j;
            known = true;
            return mergeJobProgress(j, update);
          });
        });
        qc.setQueryData<WorkspaceSummary>(qk.summary(ws), (s) =>
          s && Array.isArray(s.running_jobs)
            ? { ...s, running_jobs: s.running_jobs.map((j) => (j.id === subject ? mergeJobProgress(j, update) : j)) }
            : s,
        );
        if (!known || jobsInFlight) invalidate(qk.jobs(ws));
        if (summaryInFlight) invalidate(qk.summary(ws));
      } else {
        invalidate(qk.jobs(ws));
        invalidate(qk.summary(ws));
        if (subject) invalidate(qk.report(ws, subject));
        if (JOB_LIFECYCLE_EVENTS.has(event.type)) {
          // `can_revise` on point details depends on whether an active `verify` job targets the point.
          const kind = resolveJobKind(qc, ws, subject, event.data);
          if (kind === undefined || kind === 'verify') invalidate(qk.points(ws));
        }
      }
      break;
    }

    case 'report':
      if (subject) invalidate(qk.report(ws, subject));
      invalidate(qk.jobs(ws));
      break;
    case 'budget':
      invalidate(qk.budget(ws));
      invalidate(qk.summary(ws));
      // budget.charged with data.point_id adds to that point's cost_usd (core points slice).
      if (event.type === 'budget.charged') invalidate(qk.points(ws));
      break;
    case 'direction':
      invalidate(qk.direction(ws));
      break;
    case 'experiment':
    case 'run':
      // Imported runs and their marks (point detail page lists the runs of a point); a paper's
      // ledger values and number check follow the marks.
      invalidate(qk.runs(ws));
      invalidate(qk.plans(ws)); // the plan is compared with the runs
      // voiding a run used as evidence changes the point (no point.* event of its own)
      invalidate(qk.points(ws));
      invalidate(qk.papers(ws));
      // a run's mark decides whether figures / tables naming it are valid; an import may record
      // another data manifest (the dataset list names those runs)
      invalidate(qk.results(ws));
      invalidate(qk.datasets(ws));
      break;
    case 'dataset':
      // dataset.* (docs/dev/COMPUTE.md §11): the registry, its file status and the data manifest
      invalidate(qk.datasets(ws));
      break;
    case 'config':
      // orange.toml: [budget] limits/currency, [venues] targets, [models] routing, [locale].
      invalidate(qk.config(ws));
      invalidate(qk.plans(ws)); // [venues] targets
      invalidate(qk.judgement(ws)); // [explore] use_my_reasons
      invalidate(qk.budget(ws));
      invalidate(qk.summary(ws));
      invalidate(qk.venues(ws));
      invalidate(['routing']);
      // [privacy] modes, [permissions] overrides, routing and literature settings (also changed from the CLI)
      invalidate(qk.dataflow(ws));
      invalidate(qk.permissions(ws));
      break;
    case 'workspace':
      if (
        event.type === 'workspace.rolled_back' ||
        event.type === 'workspace.imported' ||
        event.type === 'workspace.migrated' ||
        event.type === 'workspace.id_changed'
      ) {
        // Whole research state may have changed: invalidate every query of this workspace.
        invalidate(qk.ws(ws));
        invalidate(qk.workspaces());
        invalidate(qk.routing(ws));
        invalidate(qk.compute(ws));
      } else {
        if (event.type === 'workspace.judgement_claimed') invalidate(qk.judgement(ws));
        invalidate(qk.summary(ws));
        invalidate(qk.workspaces());
      }
      break;
    default:
      break;
  }
}
