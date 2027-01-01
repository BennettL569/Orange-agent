import { lazy, Suspense, useEffect, useState, type FormEvent, type ReactNode } from 'react';
import { usePageTitle } from '../lib/usePageTitle';
import { Link, NavLink, useNavigate, useParams } from 'react-router';
import { ACTIVE_JOB_STATES, RESUMABLE_JOB_STATES, type ExploreDepth, type Job, type JobControl, type WorkspaceId } from '@orange/sdk';
import { useConfig, useJob, useJobControl, useJobs, useJudgement, useNextRating, useReport, useStartJob, useSummary } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { JobStateBadge } from '../components/domain';
import { JobContractPanel, JobQueuedNotice, StartedBy } from '../components/JobContract';
import { DraftJobResult } from '../components/PointDrafts';
import { ModelOverridesField, parseModelOverrides } from '../components/ModelOverridesField';
import { passesOn, ReasonsForStart } from '../components/PassedOnText';
import { RaiseBudgetDialog } from '../components/RaiseBudgetDialog';
import { useToast } from '../components/Toasts';
import { Dialog, EmptyState, ErrorState, Field, Loading, Meter, PageHeader, Section, TONE_CLASSES, useErrorText } from '../components/ui';
import { useT } from '../i18n/useT';
import { useJobText } from '../lib/jobText';
import { useMarkScoresSeen } from '../lib/scoresSeen';

const Markdown = lazy(() => import('../components/Markdown'));

export function ExplorePage() {
  const { ws = '', jid } = useParams();
  const { t, formatDate } = useT();
  const jobText = useJobText();
  const jobs = useJobs(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const navigate = useNavigate();
  const [dialog, setDialog] = useState(false);
  const base = `/w/${encodeURIComponent(ws)}/explore`;
  usePageTitle(jid ? `${t('web.explore.title')} ${jid}` : t('web.explore.title'), ws);

  const sorted = [...(jobs.data ?? [])].sort((a, b) => b.created_at.localeCompare(a.created_at));
  const fallback = sorted.find((j) => ACTIVE_JOB_STATES.includes(j.state)) ?? sorted[0];
  const selected = jid ?? fallback?.id;

  return (
    <>
      <PageHeader
        title={t('web.explore.title')}
        subtitle={t('web.explore.subtitle')}
        actions={
          <button type="button" className="btn btn-primary" onClick={() => setDialog(true)} disabled={readOnly} title={readOnly ? hint : undefined}>
            {t('web.explore.start')}
          </button>
        }
      />
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-[18rem_minmax(0,1fr)]">
        <nav aria-label={t('web.explore.jobs')} className="card self-start p-2">
          <h2 className="px-2 py-1 font-sans text-sm font-semibold">{t('web.explore.jobs')}</h2>
          {jobs.isPending ? (
            <Loading />
          ) : jobs.isError ? (
            <ErrorState error={jobs.error} onRetry={() => void jobs.refetch()} />
          ) : sorted.length === 0 ? (
            <p className="muted px-2 py-3 text-sm">{t('web.explore.no_jobs')}</p>
          ) : (
            <ul className="grid gap-1">
              {sorted.map((j) => (
                <li key={j.id}>
                  <NavLink
                    to={`${base}/${encodeURIComponent(j.id)}`}
                    className={() =>
                      `block rounded-md px-2 py-2 text-sm no-underline transition-colors hover:no-underline ${
                        j.id === selected
                          ? 'bg-accent-50 ring-1 ring-accent-200 dark:bg-accent-700/15 dark:ring-accent-500/50'
                          : 'hover:bg-stone-50 dark:hover:bg-stone-800'
                      }`
                    }
                    aria-current={j.id === selected ? 'page' : undefined}
                  >
                    <span className="flex items-center justify-between gap-2">
                      <span className="font-medium text-ink dark:text-stone-100">
                        {jobText.kind(j.kind)} <span className="muted font-mono text-xs">{j.id}</span>
                      </span>
                      <JobStateBadge state={j.state} />
                    </span>
                    {j.queued && ACTIVE_JOB_STATES.includes(j.state) && <span className="mr-2 text-xs">{t('jobs.queued_short')}</span>}
                    <span className="muted text-xs">{formatDate(j.created_at)}</span>
                  </NavLink>
                </li>
              ))}
            </ul>
          )}
        </nav>
        <div>{selected ? <JobView ws={ws} jid={selected} /> : <EmptyState>{t('web.explore.select_job')}</EmptyState>}</div>
      </div>
      <StartExploreDialog
        ws={ws}
        open={dialog}
        onClose={() => setDialog(false)}
        onStarted={(job) => {
          setDialog(false);
          void navigate(`${base}/${encodeURIComponent(job.id)}`);
        }}
      />
    </>
  );
}

/**
 * Controls per state. Orphaned jobs (folder unreachable at the last restart) are not terminal:
 * they can be resumed or cancelled, but not paused.
 */
const CONTROLS: Record<JobControl, (j: Job) => boolean> = {
  pause: (j) => j.state === 'running' || j.state === 'waiting_input' || j.state === 'pending',
  resume: (j) => RESUMABLE_JOB_STATES.includes(j.state),
  cancel: (j) => ACTIVE_JOB_STATES.includes(j.state),
};

/** Re-render every `ms` while `active` (elapsed-time display). */
function useNow(active: boolean, ms = 30_000): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    const id = setInterval(() => setNow(Date.now()), ms);
    return () => clearInterval(id);
  }, [active, ms]);
  return now;
}

/** Time used of the exploration window (`params.hours`, plan §5.5). */
function TimeWindow({ job, finished }: { job: Job; finished: boolean }) {
  const { t, formatNumber } = useT();
  const now = useNow(!finished);
  const hours = typeof job.params?.hours === 'number' ? job.params.hours : null;
  const start = Date.parse(job.created_at);
  if (!Number.isFinite(start)) return null;
  const end = finished && job.updated_at ? Date.parse(job.updated_at) : now;
  const used = Math.max(0, (end - start) / 3_600_000);
  const fmt = (h: number) => formatNumber(h, { maximumFractionDigits: 1 });
  if (hours === null) {
    return (
      <p className="text-sm" data-testid="job-time">
        {t('web.explore.time_elapsed', { used: fmt(used) })}
      </p>
    );
  }
  const left = Math.max(0, hours - used);
  return (
    <div>
      <p className="mb-1 flex flex-wrap justify-between gap-2 text-sm">
        <span>{t('web.explore.time_window')}</span>
        <span className="tabular-nums" data-testid="job-time">
          {t('web.explore.time_used', { used: fmt(Math.min(used, hours)), total: fmt(hours) })}
          {!finished && <span className="muted"> · {t('web.explore.time_left', { left: fmt(left) })}</span>}
        </span>
      </p>
      <Meter
        value={Math.min(used, hours)}
        max={Math.max(hours, 0.01)}
        label={t('web.explore.time_window')}
        valueText={t('web.explore.time_used', { used: fmt(Math.min(used, hours)), total: fmt(hours) })}
        tone={left < hours * 0.1 ? 'warning' : 'info'}
      />
    </div>
  );
}

/** Live job view: updated in place by `job.progress` SSE events (see live/applyEvent.ts). */
export function JobView({ ws, jid }: { ws: WorkspaceId; jid: string }) {
  const { t, label, roleLabel, formatMoney } = useT();
  const jobText = useJobText();
  const job = useJob(ws, jid);
  const control = useJobControl(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [showReport, setShowReport] = useState(false);
  const [confirmCancel, setConfirmCancel] = useState(false);
  const [raiseBudget, setRaiseBudget] = useState(false);
  const config = useConfig(ws);
  const summary = useSummary(ws);

  useEffect(() => {
    setShowReport(false);
    setConfirmCancel(false);
    setRaiseBudget(false);
  }, [jid]);

  if (job.isPending) return <Loading />;
  if (job.isError) return <ErrorState error={job.error} onRetry={() => void job.refetch()} />;
  const j = job.data;
  const p = j.progress;
  const finished = !ACTIVE_JOB_STATES.includes(j.state);
  const base = `/w/${encodeURIComponent(ws)}`;
  // Amounts of job.progress are in the job budget's currency (the project currency by default).
  const currency = p?.currency ?? config.data?.budget.currency ?? 'CNY';
  const problem = jobText.problem(j);
  const budgetPaused = j.state === 'paused' && j.reason === 'budget';
  // Rounds only mean something for explorations and self-checks (scans, analyses, verifications and
  // writing jobs run once; a writing job's `round` counts compile fixes).
  const rounds = (j.kind === 'explore' || j.kind === 'review') && (p?.max_rounds ?? 0) > 0;
  // writing, self-check and citation-support jobs belong to a paper: their own counts, and a way back to the paper
  const paperJob = j.kind === 'write' || j.kind === 'review' || j.kind === 'cite_support';
  const paperId = typeof j.params?.paper_id === 'string' ? j.params.paper_id : (p?.paper_id ?? null);
  // `progress.open_questions` is a snapshot taken when the job last reported; the summary is live.
  const openQuestions = summary.data?.open_questions ?? p?.open_questions ?? 0;

  const run = (c: JobControl) => {
    if (readOnly) return;
    control.mutate(
      { jid: j.id, control: c },
      {
        onSuccess: () => setConfirmCancel(false),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };
  // A finished job has no current phase: its last progress may still say "Verifying" (a cancel
  // stops it mid-round). The phase it failed in is worth showing.
  const phaseText = finished && j.state !== 'failed' ? label([`jobs.state.${j.state}`, `web.jobs.state.${j.state}`]) : jobText.phase(p?.phase);

  return (
    <div className="grid grid-cols-1 gap-5" data-testid={`job-${j.id}`}>
      <Section
        title={
          <span className="flex flex-wrap items-center gap-2">
            {jobText.kind(j.kind)} <span className="muted font-mono text-sm">{j.id}</span> <JobStateBadge state={j.state} />
            <StartedBy job={j} />
          </span>
        }
        actions={
          <div className="flex gap-2">
            {(Object.keys(CONTROLS) as JobControl[])
              .filter((c) => CONTROLS[c](j))
              .map((c) => (
                <button
                  key={c}
                  type="button"
                  className={`btn btn-sm ${c === 'cancel' ? 'btn-danger ml-2' : c === 'resume' && j.state === 'orphaned' ? 'btn-primary' : ''}`}
                  disabled={control.isPending || readOnly}
                  title={readOnly ? hint : undefined}
                  onClick={() => (c === 'cancel' ? setConfirmCancel(true) : run(c))}
                >
                  {t(`web.explore.control.${c}`)}
                </button>
              ))}
          </div>
        }
      >
        <JobQueuedNotice job={j} />
        {j.state === 'orphaned' ? (
          <p role="status" className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="job-orphaned">
            {problem}
          </p>
        ) : (
          problem && (
            <p role="alert" className="mb-3 text-sm text-red-700 dark:text-red-300" data-testid="job-problem">
              {problem}
            </p>
          )
        )}
        {budgetPaused && (
          <div role="status" className={`mb-3 flex flex-wrap items-center justify-between gap-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="job-budget-paused">
            <span>{t('web.explore.budget_paused')}</span>
            <button type="button" className="btn btn-sm btn-primary" onClick={() => setRaiseBudget(true)} disabled={readOnly} title={readOnly ? hint : undefined}>
              {t('web.explore.add_budget_continue')}
            </button>
          </div>
        )}
        {!p ? (
          <p className="muted text-sm">{t('web.explore.no_progress')}</p>
        ) : (
          <div className="grid gap-5">
            <div>
              <div className="mb-1 flex flex-wrap items-baseline justify-between gap-2">
                {rounds ? (
                  <p className="font-serif text-xl" data-testid="job-round">
                    {t('web.explore.round', { round: p.round, max: p.max_rounds })}
                  </p>
                ) : (
                  <span />
                )}
                <p className="text-sm">
                  <span className="muted">{t('web.explore.phase')}</span> <strong data-testid="job-phase">{phaseText}</strong>
                </p>
              </div>
              {rounds && (
                <Meter value={p.round} max={Math.max(1, p.max_rounds)} label={t('web.explore.round', { round: p.round, max: p.max_rounds })} tone="info" />
              )}
              {/* Announce only round / phase changes (not every agent update). */}
              <p className="sr-only" role="status" data-testid="job-announce">
                {rounds ? t('web.explore.announce', { round: p.round, max: p.max_rounds, phase: phaseText }) : phaseText}
              </p>
            </div>

            <TimeWindow job={j} finished={finished} />

            {paperJob && paperId && (
              <p className="text-sm">
                <Link to={`${base}/papers/${encodeURIComponent(paperId)}`} data-testid="job-paper-link">
                  {t('web.explore.paper_link', { id: paperId })}
                </Link>
              </p>
            )}

            <dl className="grid grid-cols-2 gap-3 sm:grid-cols-4">
              {j.kind === 'write' ? (
                <Stat label={t('web.explore.sections_done')} value={`${p.sections_done ?? 0}/${p.sections_total ?? 0}`} testId="stat-sections" />
              ) : j.kind === 'review' ? (
                <>
                  <Stat label={t('web.explore.review_round')} value={p.review_round ?? '—'} testId="stat-review-round" />
                  <Stat label={t('web.explore.open_blockers')} value={p.open_blockers ?? 0} testId="stat-open-blockers" />
                </>
              ) : j.kind === 'cite_support' ? (
                <Stat label={t('web.explore.pairs_checked')} value={`${p.pairs_done ?? 0}/${p.pairs_total ?? 0}`} testId="stat-pairs" />
              ) : (
                <>
                  <Stat label={t('web.explore.points_added')} value={p.points_added} testId="stat-added" />
                  <Stat label={t('web.explore.points_dropped')} value={p.points_dropped} testId="stat-dropped" />
                </>
              )}
              <Stat
                label={t('web.explore.open_questions')}
                value={openQuestions > 0 ? <Link to={`${base}/inbox`}>{openQuestions}</Link> : openQuestions}
                testId="stat-questions"
              />
              <Stat label={t('web.explore.spent')} value={formatMoney(p.spent, currency)} testId="stat-spent" />
            </dl>

            {j.kind === 'draft' && <DraftJobResult ws={ws} job={j} />}

            <div>
              <p className="mb-1 flex justify-between text-sm">
                <span>{t('web.explore.budget')}</span>
                <span className="tabular-nums" data-testid="job-spend">
                  {p.budget !== null ? `${formatMoney(p.spent, currency)} / ${formatMoney(p.budget, currency)}` : formatMoney(p.spent, currency)}
                </span>
              </p>
              {p.budget !== null && p.budget > 0 && (
                <Meter
                  value={p.spent}
                  max={p.budget}
                  label={t('web.explore.budget')}
                  tone={p.spent / p.budget > 0.9 ? 'danger' : p.spent / p.budget > 0.75 ? 'warning' : 'accent'}
                />
              )}
              {!finished && !budgetPaused && p.budget != null && (
                <button type="button" className="btn btn-sm mt-2" onClick={() => setRaiseBudget(true)} disabled={readOnly} title={readOnly ? hint : undefined}>
                  {t('web.explore.add_budget')}
                </button>
              )}
            </div>

            <div>
              <h3 className="label">{t('web.explore.agents')}</h3>
              {/* A paused / orphaned job's last snapshot names agents that are not working any more. */}
              {p.agents.length === 0 || finished || j.state === 'paused' || j.state === 'orphaned' ? (
                <p className="muted text-sm">{finished ? t('web.explore.agents_done') : t('web.explore.agents_idle')}</p>
              ) : (
                <ul className="grid gap-2" data-testid="job-agents">
                  {p.agents.map((a, i) => (
                    <li key={`${a.role}-${i}`} className="flex flex-wrap items-baseline gap-x-3 rounded-md border border-stone-200/60 bg-stone-50 px-3 py-2 text-sm dark:border-stone-800 dark:bg-stone-800/50">
                      <span className="shrink-0 font-medium sm:w-48">{roleLabel(a.role)}</span>
                      <span className="muted">{jobText.activity(a)}</span>
                    </li>
                  ))}
                </ul>
              )}
            </div>
          </div>
        )}
        <JobContractPanel job={j} />
        <JobParams job={j} />
      </Section>

      <Dialog
        open={confirmCancel}
        onClose={() => setConfirmCancel(false)}
        title={t('web.explore.cancel_confirm.title', { id: j.id })}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setConfirmCancel(false)}>
              {t('web.explore.cancel_confirm.keep')}
            </button>
            {CONTROLS.pause(j) && (
              <button type="button" className="btn" disabled={control.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => run('pause')}>
                {t('web.explore.cancel_confirm.pause_instead')}
              </button>
            )}
            <button type="button" className="btn btn-danger" disabled={control.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => run('cancel')}>
              {t('web.explore.cancel_confirm.confirm')}
            </button>
          </>
        }
      >
        <p className="text-sm">{t('web.explore.cancel_confirm.body')}</p>
      </Dialog>

      <RaiseBudgetDialog ws={ws} open={raiseBudget} onClose={() => setRaiseBudget(false)} job={j} resume={budgetPaused} />

      {j.kind === 'explore' && finished && <RateFirst ws={ws} jid={j.id} />}

      {/* only jobs that wrote one (failed explorations, scans and analyses have none: a 404) */}
      {j.has_report && (
        <Section
          title={t('web.explore.report')}
          actions={
            <button type="button" className="btn btn-sm" aria-expanded={showReport} onClick={() => setShowReport((s) => !s)}>
              {showReport ? t('web.explore.hide_report') : t('web.explore.show_report')}
            </button>
          }
        >
          {showReport ? <Report ws={ws} jid={j.id} /> : <p className="muted text-sm">{t('web.explore.report_hint')}</p>}
        </Section>
      )}
    </div>
  );
}

function Stat({ label, value, testId }: { label: string; value: ReactNode; testId?: string }) {
  return (
    <div className="rounded-md border border-stone-200 px-3 py-2 dark:border-stone-700/80">
      <dt className="muted text-xs">{label}</dt>
      <dd className="font-serif text-xl tabular-nums" data-testid={testId}>
        {value}
      </dd>
    </div>
  );
}

function JobParams({ job }: { job: Job }) {
  const { t } = useT();
  const entries = Object.entries(job.params ?? {}).filter(([, v]) => v !== null && v !== undefined && typeof v !== 'object');
  if (entries.length === 0) return null;
  return (
    <details className="mt-4 text-sm">
      <summary className="muted cursor-pointer">{t('web.explore.params')}</summary>
      <dl className="mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1">
        {entries.map(([k, v]) => (
          <div key={k} className="contents">
            <dt className="muted font-mono text-xs">{k}</dt>
            <dd>{String(v)}</dd>
          </div>
        ))}
      </dl>
    </details>
  );
}

/** Before the user looks at the report: the new research points wait to be rated blind, until the set is done. */
function RateFirst({ ws, jid }: { ws: WorkspaceId; jid: string }) {
  const { t } = useT();
  const next = useNextRating(ws).data;
  if (!next?.pid || next.job_id !== jid) return null; // the set belongs to the latest exploration only
  return (
    <div className="card flex flex-wrap items-center justify-between gap-3 p-4 text-sm sm:px-5" data-testid="rate-first">
      <p className="min-w-0 flex-1 basis-64">{t('web.rate.line', { count: next.size - next.done })}</p>
      <Link className="btn btn-primary" to={`/w/${encodeURIComponent(ws)}/points/rate`}>
        {t('web.rate.start')}
      </Link>
    </div>
  );
}

function Report({ ws, jid }: { ws: WorkspaceId; jid: string }) {
  const report = useReport(ws, jid, true);
  useMarkScoresSeen(ws, report.data?.match(/\bP\d{4,}\b/g) ?? []); // it tells the scores and conclusions
  if (report.isPending) return <Loading />;
  if (report.isError) return <ErrorState error={report.error} onRetry={() => void report.refetch()} />;
  return (
    <Suspense fallback={<Loading />}>
      <Markdown>{report.data}</Markdown>
    </Suspense>
  );
}

const DEPTHS: ExploreDepth[] = ['quick', 'standard', 'deep'];

export function StartExploreDialog({
  ws,
  open,
  onClose,
  onStarted,
}: {
  ws: WorkspaceId;
  open: boolean;
  onClose: () => void;
  onStarted: (job: Job) => void;
}) {
  const { t } = useT();
  const config = useConfig(ws);
  const start = useStartJob(ws);
  const judgement = useJudgement(ws, open);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  const cfg = config.data;
  const defaults = {
    hours: String(cfg?.explore?.max_hours ?? 8),
    budget: String(cfg?.budget.explore_window ?? 50),
    rounds: String(cfg?.explore?.max_rounds ?? 10),
    depth: (cfg?.points?.verify_depth ?? 'standard') as ExploreDepth,
    preventSleep: false,
    models: '',
    withoutReasons: false,
  };
  const [form, setForm] = useState<typeof defaults | null>(null);
  const [unsaved, setUnsaved] = useState(0);
  // (Re)initialise from the project config each time the dialog opens.
  useEffect(() => {
    if (!open) setForm(null);
  }, [open]);
  const values = form ?? defaults;
  const update = (patch: Partial<typeof defaults>) => setForm({ ...values, ...patch });
  const currency = cfg?.budget.currency ?? 'CNY';
  const overrides = parseModelOverrides(values.models);
  // the user's reasons are sent as they were shown: not before they are, and not while one is being changed
  const held = readOnly || Boolean(overrides.invalid) || judgement.isPending || unsaved > 0;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (held) return;
    start.mutate(
      {
        kind: 'explore',
        params: {
          hours: Number(values.hours),
          budget: Number(values.budget),
          max_rounds: Number(values.rounds),
          depth: values.depth,
          prevent_sleep: values.preventSleep,
          ...(overrides.models ? { models: overrides.models } : {}),
          ...(passesOn(judgement.data, values.withoutReasons) ? { use_my_reasons: true } : {}),
        },
      },
      { onSuccess: onStarted },
    );
  };

  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={t('web.explore.dialog.title')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form="start-explore" className="btn btn-primary" disabled={start.isPending || held} title={readOnly ? hint : undefined}>
            {t('web.explore.dialog.submit')}
          </button>
        </>
      }
    >
      <form id="start-explore" onSubmit={submit}>
        <p className="muted mb-4 text-sm">{t('web.explore.dialog.intro')}</p>
        <div className="grid grid-cols-2 gap-x-3">
          <Field label={t('web.explore.dialog.hours')} htmlFor="ex-hours">
            <input id="ex-hours" type="number" min={0.5} step={0.5} className="input" value={values.hours} onChange={(e) => update({ hours: e.target.value })} required />
          </Field>
          <Field label={t('web.explore.dialog.budget', { currency })} htmlFor="ex-budget">
            <input id="ex-budget" type="number" min={0} step={1} className="input" value={values.budget} onChange={(e) => update({ budget: e.target.value })} required />
          </Field>
          <Field label={t('web.explore.dialog.rounds')} htmlFor="ex-rounds">
            <input id="ex-rounds" type="number" min={1} step={1} className="input" value={values.rounds} onChange={(e) => update({ rounds: e.target.value })} required />
          </Field>
          <Field label={t('web.explore.dialog.depth')} htmlFor="ex-depth">
            <select id="ex-depth" className="input" value={values.depth} onChange={(e) => update({ depth: e.target.value as ExploreDepth })}>
              {DEPTHS.map((d) => (
                <option key={d} value={d}>
                  {t(`web.explore.depth.${d}`)}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <p className="muted mb-3 text-xs">{t(`web.explore.depth_hint.${values.depth}`)}</p>
        <label className="flex items-start gap-2 text-sm" htmlFor="ex-sleep">
          <input id="ex-sleep" type="checkbox" className="mt-0.5" checked={values.preventSleep} onChange={(e) => update({ preventSleep: e.target.checked })} />
          <span>
            {t('web.explore.dialog.prevent_sleep')}
            <span className="muted block text-xs">{t('web.explore.dialog.sleep_hint')}</span>
          </span>
        </label>
        <ModelOverridesField id="ex-models" value={values.models} onChange={(models) => update({ models })} />
        {start.isError && (
          <p role="alert" className="mt-3 text-sm text-red-700 dark:text-red-300">
            {errorText(start.error)}
          </p>
        )}
      </form>
      {/* outside the form: it has one of its own */}
      <div className="mt-4">
        <ReasonsForStart ws={ws} notThisTime={values.withoutReasons} onNotThisTime={(withoutReasons) => update({ withoutReasons })} unsaved={unsaved} setUnsaved={setUnsaved} onLeave={onClose} />
      </div>
    </Dialog>
  );
}
