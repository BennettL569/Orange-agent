import { Link, useParams } from 'react-router';
import { ACTIVE_JOB_STATES, type Job } from '@orange/sdk';
import { useAppConfig } from '../api/hooks';
import { useT } from '../i18n/useT';
import { Badge, TONE_CLASSES } from './ui';

const STATUS_TONE = { passed: 'success', failed: 'danger', not_applicable: 'neutral', error: 'warning' } as const;

/** Who started the job (delegation ledger, plan D1′): you, the chat agent, automatic verification, an answer, the API.
 * A job the chat agent started links back to its conversation. */
export function StartedBy({ job }: { job: Job }) {
  const { t, label } = useT();
  const { ws } = useParams();
  const via = job.delegation?.via;
  if (!via) return null;
  const text = label(`jobs.via.${via}`, { question: job.delegation?.question_id ?? '' });
  const conversationId = job.delegation?.conversation_id;
  if (via === 'chat' && conversationId && ws) {
    return (
      <Link
        to={`/w/${encodeURIComponent(ws)}/chat/${encodeURIComponent(conversationId)}`}
        className="muted text-xs font-normal"
        data-testid="job-started-by"
        title={t('web.explore.started_by')}
      >
        {text}
      </Link>
    );
  }
  return (
    <span className="muted text-xs font-normal" data-testid="job-started-by" title={t('web.explore.started_by')}>
      {text}
    </span>
  );
}

/** A job that waits for a free slot of `[jobs] max_running` (machine-wide). */
export function JobQueuedNotice({ job }: { job: Job }) {
  const { label } = useT();
  const app = useAppConfig();
  if (!job.queued || !ACTIVE_JOB_STATES.includes(job.state)) return null;
  const limit = app.data?.jobs?.max_running ?? 4;
  return (
    <p role="status" className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.info}`} data-testid="job-queued">
      {label('jobs.queued', { limit })}
    </p>
  );
}

/**
 * The job's acceptance criteria and, once it ended, the verification receipt (each criterion checked
 * against the workspace: met / not met / not applicable). A failed check does not change the job's
 * state: it tells you what to look at.
 */
export function JobContractPanel({ job }: { job: Job }) {
  const { t, label } = useT();
  const criteria = job.contract?.acceptance_criteria ?? [];
  const receipt = job.receipt;
  const terminal = !ACTIVE_JOB_STATES.includes(job.state);
  if (!criteria.length && !receipt && !terminal) return null;
  const results = new Map((receipt?.criteria ?? []).map((c) => [c.id, c.status] as const));
  const ids = criteria.length ? criteria.map((c) => c.id) : [...results.keys()];
  const summary = !receipt
    ? label(terminal ? 'jobs.receipt.missing' : 'jobs.receipt.pending')
    : receipt.status === 'error'
      ? label('jobs.receipt.error')
      : receipt.passed
        ? label('jobs.receipt.passed')
        : label('jobs.receipt.failed');
  const tone = !receipt ? 'neutral' : receipt.status === 'error' ? 'warning' : receipt.passed ? 'success' : 'danger';
  return (
    <details className="mt-4 text-sm" data-testid="job-receipt" open={receipt ? !receipt.passed : false}>
      <summary className="cursor-pointer">
        <span className="muted">{label('jobs.receipt.title')}</span> <Badge tone={tone}>{summary}</Badge>
      </summary>
      <ul className="mt-2 grid gap-1">
        {ids.map((id) => {
          const status = results.get(id);
          const evidence = receipt?.criteria?.find((c) => c.id === id)?.evidence;
          const reasonKey = typeof evidence?.reason === 'string' ? `jobs.receipt.reason.${evidence.reason}` : null;
          const reasonLabel = reasonKey ? label(reasonKey) : null;
          return (
            <li key={id} className="flex flex-wrap items-baseline gap-2">
              {status ? <Badge tone={STATUS_TONE[status as keyof typeof STATUS_TONE]}>{label(`jobs.receipt.status.${status}`)}</Badge> : terminal ? null : <Badge>{t('web.explore.criterion_open')}</Badge>}
              <span>{label(`jobs.criterion.${id}`)}</span>
              {reasonLabel && reasonKey !== reasonLabel ? <span className="muted text-xs w-full">{reasonLabel}</span> : null}
            </li>
          );
        })}
      </ul>
    </details>
  );
}
