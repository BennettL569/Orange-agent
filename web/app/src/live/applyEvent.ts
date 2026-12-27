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
      invalidate(qk.summary(ws));
      break;
    case 'venue':
      // Imported profiles / changed targets: names, priorities and verdict-derived columns.
      invalidate(qk.venues(ws));
      invalidate(qk.points(ws));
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
        event.type === 'workspace.migrated'
      ) {
        // Whole research state may have changed: invalidate every query of this workspace.
        invalidate(qk.ws(ws));
        invalidate(qk.workspaces());
        invalidate(qk.routing(ws));
        invalidate(qk.compute(ws));
      } else {
        invalidate(qk.summary(ws));
        invalidate(qk.workspaces());
      }
      break;
    default:
      break;
  }
}
