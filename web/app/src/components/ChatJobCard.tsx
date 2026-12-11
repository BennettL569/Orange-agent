/**
 * Live job and sub-agent progress under a chat tool call that started a job (plan §6 M1: "子 agent 进度").
 *
 * Reuses the exploration panel's building blocks: `useJob` (kept live by the workspace SSE stream),
 * `JobStateBadge`, `useJobText`, `Meter`, `roleLabel`, `StartedBy` and `JobQueuedNotice`. The card shows
 * the kind, id and state, the phase, the round, the working agents (or "no agent is working" once the
 * job finished / paused / orphaned), spend vs budget, open questions and a link to the exploration
 * panel. A result with `started: false, reason: "already_running"` adds a note; an unknown job (404)
 * shows a short muted line. Only phase / state changes are announced politely, not every agent update.
 */
import { Link } from 'react-router';
import { ACTIVE_JOB_STATES, isApiError } from '@orange/sdk';
import { useJob } from '../api/hooks';
import { useT } from '../i18n/useT';
import { useJobText } from '../lib/jobText';
import { JobStateBadge } from './domain';
import { JobQueuedNotice, StartedBy } from './JobContract';
import { ErrorState, Meter, TONE_CLASSES } from './ui';

export default function ChatJobCard({ ws, jid, alreadyRunning }: { ws: string; jid: string; alreadyRunning?: boolean }) {
  const { t, label, roleLabel, formatMoney } = useT();
  const jobText = useJobText();
  const job = useJob(ws, jid);
  const base = `/w/${encodeURIComponent(ws)}`;

  if (job.isPending) {
    return <p className="muted mt-2 text-xs" data-testid="chat-job-loading">…</p>;
  }
  if (job.isError) {
    // Only a 404 means the job is gone; any other error is retryable.
    if (isApiError(job.error) && job.error.status === 404) {
      return (
        <p className="muted mt-2 text-xs" data-testid="chat-job-unknown">
          {t('web.chat.job_unknown')}
        </p>
      );
    }
    return (
      <div className="mt-2">
        <ErrorState error={job.error} onRetry={() => void job.refetch()} />
      </div>
    );
  }
  if (!job.data) {
    return (
      <p className="muted mt-2 text-xs" data-testid="chat-job-unknown">
        {t('web.chat.job_unknown')}
      </p>
    );
  }
  const j = job.data;
  const p = j.progress;
  const finished = !ACTIVE_JOB_STATES.includes(j.state);
  const idle = finished || j.state === 'paused' || j.state === 'orphaned';
  const currency = p?.currency ?? 'CNY';
  const rounds = j.kind === 'explore' && (p?.max_rounds ?? 0) > 0;
  const phaseText = finished && j.state !== 'failed' ? label([`jobs.state.${j.state}`, `web.jobs.state.${j.state}`]) : jobText.phase(p?.phase);
  const openQuestions = p?.open_questions ?? 0;

  return (
    <div className={`mt-2 rounded-md border p-3 ${TONE_CLASSES.info}`} data-testid="chat-job-card">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">{jobText.kind(j.kind)}</span>
        <span className="muted font-mono text-xs">{j.id}</span>
        <JobStateBadge state={j.state} />
        <StartedBy job={j} />
      </div>
      <JobQueuedNotice job={j} />
      {alreadyRunning && (
        <p className="mt-2 text-xs" data-testid="chat-job-already-running">
          {t('web.chat.job_already_running')}
        </p>
      )}
      {p && (
        <div className="mt-2 grid gap-2 text-sm">
          <p>
            <span className="muted">{t('web.chat.job_phase')}</span> <strong data-testid="chat-job-phase">{phaseText}</strong>
            {rounds && (
              <span className="ml-2" data-testid="chat-job-round">
                {t('web.explore.round', { round: p.round, max: p.max_rounds })}
              </span>
            )}
          </p>
          {p.agents.length === 0 || idle ? (
            <p className="muted text-xs">{t('web.chat.job_no_agents')}</p>
          ) : (
            <ul className="grid gap-1" data-testid="chat-job-agents">
              {p.agents.map((a, i) => (
                <li key={`${a.role}-${i}`} className="flex flex-wrap items-baseline gap-x-2 text-xs">
                  <span className="font-medium">{roleLabel(a.role)}</span>
                  <span className="muted">{jobText.activity(a)}</span>
                </li>
              ))}
            </ul>
          )}
          <p className="text-xs" data-testid="chat-job-spend">
            {p.budget !== null ? `${formatMoney(p.spent, currency)} / ${formatMoney(p.budget, currency)}` : formatMoney(p.spent, currency)}
          </p>
          {p.budget !== null && p.budget > 0 && (
            <Meter value={p.spent} max={p.budget} label={t('web.chat.job_budget')} tone={p.spent / p.budget > 0.9 ? 'danger' : 'accent'} />
          )}
          {openQuestions > 0 && (
            <Link to={`${base}/inbox`} className="text-xs" data-testid="chat-job-questions">
              {t('web.chat.job_questions', { count: openQuestions })}
            </Link>
          )}
          {/* Announce only phase / state changes, not every agent update (as the exploration panel does). */}
          <p className="sr-only" role="status" data-testid="chat-job-announce">
            {phaseText}
          </p>
        </div>
      )}
      <Link to={`${base}/explore/${encodeURIComponent(j.id)}`} className="mt-2 inline-block text-xs" data-testid="chat-job-open">
        {t('web.chat.job_open')}
      </Link>
    </div>
  );
}