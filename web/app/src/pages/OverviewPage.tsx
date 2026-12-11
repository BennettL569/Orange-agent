import { Link, useParams } from 'react-router';
import { POINT_STATUSES } from '@orange/sdk';
import { useQuestions, useSummary } from '../api/hooks';
import { JobStateBadge, STATUS_TONE } from '../components/domain';
import { Badge, EmptyState, ErrorState, Loading, Meter, PageHeader, Section, TONE_CLASSES } from '../components/ui';
import { useT } from '../i18n/useT';
import { useJobText } from '../lib/jobText';
import { usePageTitle } from '../lib/usePageTitle';

export function OverviewPage() {
  const { ws = '' } = useParams();
  const { t, label, roleLabel, formatMoney } = useT();
  const jobText = useJobText();
  const summary = useSummary(ws);
  const questions = useQuestions(ws, 'open');
  const base = `/w/${encodeURIComponent(ws)}`;
  usePageTitle(t('web.overview.title'), ws);

  if (summary.isPending) return <Loading />;
  if (summary.isError) return <ErrorState error={summary.error} onRetry={() => void summary.refetch()} />;
  const s = summary.data;
  const budget = s.budget;
  const ratio = budget.limit ? budget.spent / budget.limit : 0;
  const total = Object.entries(s.counts_by_status)
    .filter(([status]) => status !== 'archived')
    .reduce((acc, [, n]) => acc + (n ?? 0), 0);
  const blockingFirst = [...(questions.data ?? [])].sort((a, b) => Number(b.blocking) - Number(a.blocking)).slice(0, 3);

  return (
    <>
      <PageHeader title={t('web.overview.title')} subtitle={t('web.overview.points_total', { count: total })} />
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-3">
        <Section title={t('web.overview.by_status')} className="lg:col-span-2">
          <ul className="grid grid-cols-2 gap-2 sm:grid-cols-3 md:grid-cols-4">
            {POINT_STATUSES.filter((st) => st !== 'archived').map((status) => {
              const n = s.counts_by_status[status] ?? 0;
              return (
                <li key={status}>
                  <Link
                    to={`${base}/points?status=${status}`}
                    // Zero counts: a neutral tone instead of opacity, which pushed the text below 3:1.
                    className={`flex items-center justify-between rounded-md border px-3 py-2 no-underline transition-colors hover:no-underline hover:brightness-[0.98] dark:hover:brightness-110 ${
                      n === 0 ? `${TONE_CLASSES.neutral} border-dashed` : TONE_CLASSES[STATUS_TONE[status]]
                    }`}
                  >
                    <span className="text-sm">{label(`points.status.${status}`)}</span>
                    <span className="font-serif text-xl font-semibold tabular-nums">{n}</span>
                  </Link>
                </li>
              );
            })}
          </ul>
          <p className="muted mt-3 text-xs">{t('web.overview.archived_count', { count: s.counts_by_status.archived ?? 0 })}</p>
        </Section>

        <Section title={t('web.overview.budget')}>
          <p className="mb-2 font-serif text-2xl tabular-nums">
            {formatMoney(budget.spent, budget.currency)}
            {budget.limit !== null && <span className="muted text-base"> / {formatMoney(budget.limit, budget.currency)}</span>}
          </p>
          {budget.limit !== null ? (
            <Meter
              value={budget.spent}
              max={budget.limit}
              label={t('web.overview.budget')}
              tone={ratio > 0.9 ? 'danger' : ratio > 0.75 ? 'warning' : 'accent'}
              valueText={t('web.common.percent_used', { value: ratio })}
            />
          ) : (
            <p className="muted text-sm">{t('web.overview.no_limit')}</p>
          )}
          {budget.by_role && Object.keys(budget.by_role).length > 0 && (
            <dl className="mt-4 grid grid-cols-[1fr_auto] gap-x-3 gap-y-1 text-sm">
              {Object.entries(budget.by_role)
                .sort((a, b) => b[1] - a[1])
                .slice(0, 5)
                .map(([role, amount]) => (
                  <div key={role} className="contents">
                    <dt className="muted">{roleLabel(role)}</dt>
                    <dd className="text-right tabular-nums">{formatMoney(amount, budget.currency)}</dd>
                  </div>
                ))}
            </dl>
          )}
        </Section>

        <Section
          title={t('web.overview.open_questions', { count: s.open_questions })}
          actions={
            <Link to={`${base}/inbox`} className="text-sm">
              {t('web.overview.go_inbox')}
            </Link>
          }
          className="lg:col-span-2"
        >
          {blockingFirst.length === 0 ? (
            <EmptyState>{t('web.inbox.empty')}</EmptyState>
          ) : (
            <ul className="grid gap-2">
              {blockingFirst.map((q) => (
                <li key={q.id} className="flex flex-wrap items-baseline gap-2">
                  {q.blocking && <Badge tone="warning">{t('web.inbox.blocking')}</Badge>}
                  <Link to={`${base}/inbox#${q.id}`}>{q.text}</Link>
                </li>
              ))}
            </ul>
          )}
        </Section>

        <Section title={t('web.overview.running_jobs')}>
          {s.running_jobs.length === 0 ? (
            <EmptyState>{t('web.overview.no_jobs')}</EmptyState>
          ) : (
            <ul className="grid gap-3">
              {s.running_jobs.map((job) => (
                <li key={job.id}>
                  <div className="flex flex-wrap items-center gap-2">
                    <Link to={`${base}/explore/${encodeURIComponent(job.id)}`} className="font-medium">
                      {jobText.kind(job.kind)} · {job.id}
                    </Link>
                    <JobStateBadge state={job.state} />
                  </div>
                  {job.state === 'orphaned' && <p className="muted mt-1 text-xs">{jobText.problem(job)}</p>}
                  {job.progress && job.kind === 'explore' && job.progress.max_rounds > 0 && (
                    <div className="mt-1.5">
                      <Meter
                        value={job.progress.round}
                        max={job.progress.max_rounds}
                        label={t('web.explore.round', { round: job.progress.round, max: job.progress.max_rounds })}
                        tone="info"
                      />
                      <p className="muted mt-1 text-xs" data-testid={`overview-job-${job.id}`}>
                        {t('web.explore.round', { round: job.progress.round, max: job.progress.max_rounds })}
                        {job.progress.phase && ` · ${jobText.phase(job.progress.phase)}`}
                      </p>
                    </div>
                  )}
                  {job.progress && !(job.kind === 'explore' && job.progress.max_rounds > 0) && job.progress.phase && (
                    <p className="muted mt-1 text-xs">{jobText.phase(job.progress.phase)}</p>
                  )}
                </li>
              ))}
            </ul>
          )}
        </Section>
      </div>
    </>
  );
}
