import type { AgentActivity, Job, JobKind } from '@orange/sdk';
import { humanizeKey, useT, type MessageValues } from '../i18n/useT';

/**
 * Localized texts of a job (contract: `job.progress` carries stable keys).
 *
 * - phase: `explore.phase.<phase>` (then older `jobs.phase.*` / `web.jobs.phase.*`, else humanized);
 * - agent activity: `explore.activity.<activity_key>` formatted with `args`; without a key (or a
 *   message for it) the free-text `activity` the server sent;
 * - kind: `jobs.kind.<kind>` / `web.jobs.kind.<kind>`;
 * - problem: why a job stopped — `errors.<reason>` (e.g. `jobs.orphaned`) or the error message.
 */
export function useJobText() {
  const { label, tryT, t } = useT();
  return {
    phase: (phase: string | null | undefined): string =>
      phase ? label([`explore.phase.${phase}`, `jobs.phase.${phase}`, `web.jobs.phase.${phase}`]) : '—',

    activity: (agent: AgentActivity): string => {
      const key = typeof agent.activity_key === 'string' ? agent.activity_key : '';
      if (key) {
        const text = tryT(`explore.activity.${key}`, (agent.args ?? undefined) as MessageValues | undefined);
        if (text) return text;
      }
      if (typeof agent.activity === 'string' && agent.activity) return agent.activity;
      return key ? humanizeKey(key) : '';
    },

    kind: (kind: JobKind | string): string => label([`jobs.kind.${kind}`, `web.jobs.kind.${kind}`]),

    /** Explanation shown on the job: orphaned → `errors.jobs.orphaned`; failed → `errors.<reason>` or `error`. */
    problem: (job: Pick<Job, 'state' | 'reason' | 'error'>): string | null => {
      if (job.state === 'orphaned') return tryT('errors.jobs.orphaned') ?? t('web.explore.orphaned_hint');
      const reason = typeof job.reason === 'string' && job.reason ? job.reason : null;
      const coded = reason && reason.includes('.') ? tryT(`errors.${reason}`) : null;
      if (job.state === 'failed') return coded ?? job.error ?? null;
      return job.error ? (coded ?? job.error) : null;
    },
  };
}
