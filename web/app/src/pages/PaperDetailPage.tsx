import { useEffect, useId, useState } from 'react';
import { Link, useParams } from 'react-router';
import {
  ACTIVE_JOB_STATES,
  ApiError,
  type EventActor,
  type Job,
  type PaperDetail,
  type PaperGate,
  type PaperHistoryEntry,
  type PaperUserAction,
  type TaskModels,
  type WorkspaceId,
  isApiError,
} from '@orange/sdk';
import { useJobs, useMarkPaper, usePaper, usePaperGates, useStartPaperWriting } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { JobStateBadge, PaperStatusBadge } from '../components/domain';
import { ModelOverridesField, parseModelOverrides } from '../components/ModelOverridesField';
import { AiUsePanel, BuildPanel, ChecksPanel, OutlinePanel, ReferencesPanel, SectionsPanel } from '../components/PaperPanels';
import { PaperFormat } from '../components/PaperFormat';
import { AcceptFormatDialog } from '../components/PaperNames';
import { ValuesPanel } from '../components/PaperValues';
import { WordPanel } from '../components/PaperWord';
import { ReviewsPanel } from '../components/PaperReviews';
import { PaperCiteSupport } from '../components/PaperCiteSupport';
import { PaperReproPanel } from '../components/ReproPanel';
import { useToast } from '../components/Toasts';
import { Badge, Dialog, EmptyState, ErrorState, Loading, NotCurrentNotice, Section, TONE_CLASSES, isPassingError, useErrorText } from '../components/ui';
import { useVenueName } from '../components/venueNames';
import { useT, type Translator } from '../i18n/useT';
import { useJobText } from '../lib/jobText';
import { formatSentence, gateText, historyText, useSectionLabel } from '../lib/paperText';
import { usePageTitle } from '../lib/usePageTitle';

/** Statuses in which no build or writing job is possible. */
const CLOSED = new Set(['cancelled', 'archived']);

/** The newest writing or review job of the paper (`params.paper_id`). */
function usePaperJob(ws: WorkspaceId, pid: string): Job | undefined {
  const jobs = useJobs(ws);
  return [...(jobs.data ?? [])]
    .filter((j) => (j.kind === 'write' || j.kind === 'review') && j.params?.paper_id === pid)
    .sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
}

/** The newest citation-support check job of the paper (`params.paper_id`). */
function useCiteSupportJob(ws: WorkspaceId, pid: string): Job | undefined {
  const jobs = useJobs(ws);
  return [...(jobs.data ?? [])]
    .filter((j) => j.kind === 'cite_support' && j.params?.paper_id === pid)
    .sort((a, b) => b.created_at.localeCompare(a.created_at))[0];
}

/**
 * One paper project (docs/dev/WRITING.md): status and timeline, the outline, the sections, the safe
 * build, the checks, proposed references, the AI-use ledger, the self-check rounds and the
 * "ready to submit" checklist. Everything the server refuses is shown with its reason.
 */
export function PaperDetailPage() {
  const { ws = '', pid = '' } = useParams();
  const { t } = useT();
  const paper = usePaper(ws, pid);
  const job = usePaperJob(ws, paper.data?.id ?? pid);
  const citeSupportJob = useCiteSupportJob(ws, paper.data?.id ?? pid);
  const gates = usePaperGates(ws, paper.data?.id ?? pid, Boolean(paper.data && !paper.data.toml_error));
  usePageTitle(paper.data ? `${paper.data.id} ${paper.data.title}` : pid, ws);

  if (paper.isPending) return <Loading />;
  // a later request that failed takes the page away only when the paper is gone: an open dialog or editor keeps its text
  if (!paper.data || (isApiError(paper.error) && paper.error.status === 404)) return <ErrorState error={paper.error} onRetry={() => void paper.refetch()} />;
  const p = paper.data;
  const base = `/w/${encodeURIComponent(ws)}`;
  const jobActive = Boolean(job && ACTIVE_JOB_STATES.includes(job.state));
  // running now (a paused or waiting job makes no model call that could race with an edit)
  const jobRunning = Boolean(job && (job.state === 'running' || job.state === 'pending'));
  const gatesStale = !p.toml_error && gates.isError && gates.data !== undefined && isPassingError(gates.error);
  const gatesFailed = !p.toml_error && gates.isError && !gatesStale;
  const effectiveGates = p.toml_error || gatesFailed ? undefined : gates.data;

  return (
    <article aria-labelledby="paper-title" className="grid grid-cols-1 gap-5">
      <nav aria-label={t('web.common.breadcrumb')} className="text-sm">
        <Link to={`${base}/papers`}>← {t('web.nav.papers')}</Link>
      </nav>
      {paper.isError && <NotCurrentNotice error={paper.error} onRetry={() => void paper.refetch()} />}
      <PaperHeader ws={ws} paper={p} job={job} jobActive={jobActive} />
      {p.toml_error && <TomlError paper={p} />}
      {job && <PaperJob ws={ws} job={job} />}
      <div className="grid grid-cols-1 gap-5 lg:grid-cols-5">
        <div className="grid min-w-0 grid-cols-1 content-start gap-5 lg:col-span-3">
          <OutlinePanel ws={ws} paper={p} jobRunning={jobRunning} />
          <SectionsPanel ws={ws} paper={p} />
          <BuildPanel ws={ws} paper={p} canBuild={!CLOSED.has(p.status) && !jobActive} />
          <PaperFormat ws={ws} paper={p} canChange={!CLOSED.has(p.status) && !jobActive} />
          <WordPanel ws={ws} paper={p} canExport={!CLOSED.has(p.status) && !jobActive} />
          <ChecksPanel ws={ws} paper={p} />
          <ValuesPanel ws={ws} paper={p} />
          <ReviewsPanel ws={ws} paper={p} jobActive={jobActive} gates={effectiveGates} />
          <PaperCiteSupport ws={ws} paper={p} job={citeSupportJob} />
        </div>
        <div className="grid min-w-0 grid-cols-1 content-start gap-5 lg:col-span-2">
          <Checklist
            ws={ws}
            paper={p}
            gates={effectiveGates}
            gatesError={gatesFailed ? gates.error : null}
            gatesStaleError={gatesStale ? gates.error : null}
            onRetryGates={() => void gates.refetch()}
            loading={gates.isPending && gates.fetchStatus !== 'idle'}
          />
          <ReferencesPanel ws={ws} paper={p} />
          <AiUsePanel ws={ws} paper={p} />
          <PaperReproPanel ws={ws} paperId={p.id} />
          <Timeline paper={p} />
        </div>
      </div>
    </article>
  );
}

/** paper.toml does not validate: the error in the UI language, with the place of each problem. */
function TomlError({ paper: p }: { paper: PaperDetail }) {
  const { t } = useT();
  const errorText = useErrorText();
  const err = p.toml_error!;
  const details = err.details ?? {};
  const where = (Array.isArray(details.errors) ? details.errors : []) as { loc?: unknown; msg?: unknown }[];
  const text = errorText(new ApiError(422, err.code, err.message ?? '', details));
  // no localized message (an unknown code, or details missing): say which file the server's text is about
  const raw = text === (err.message ?? '');
  return (
    <div role="alert" className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`} data-testid="toml-error">
      <p>
        {raw && `${t('web.paper.toml_error', { dir: p.dir })} `}
        {text}
      </p>
      {where.length > 0 && (
        <ul className="mt-1 font-mono text-xs">
          {where.slice(0, 20).map((e, i) => (
            <li key={i}>{t('web.paper.toml_error_where', { loc: String(e.loc ?? ''), msg: String(e.msg ?? '') })}</li>
          ))}
        </ul>
      )}
    </div>
  );
}

// -- header -----------------------------------------------------------------------------------------

/** Status actions shown in the header (the outline and "ready to submit" have their own places). */
const HEADER_ACTIONS: PaperUserAction[] = ['reopen', 'resume', 'restore', 'cancel', 'archive'];
const ASK_REASON = new Set<PaperUserAction>(['cancel', 'archive']);

function PaperHeader({ ws, paper: p, job, jobActive }: { ws: WorkspaceId; paper: PaperDetail; job: Job | undefined; jobActive: boolean }) {
  const { t, label } = useT();
  const venueName = useVenueName(ws);
  const mark = useMarkPaper(ws, p.id);
  const write = useStartPaperWriting(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [confirm, setConfirm] = useState<PaperUserAction | null>(null);
  const [reason, setReason] = useState('');
  const [writing, setWriting] = useState(false);
  const reasonId = useId();
  const base = `/w/${encodeURIComponent(ws)}`;
  const actions = HEADER_ACTIONS.filter((a) => p.actions.includes(a));
  const canWrite = !CLOSED.has(p.status) && p.status !== 'reviewing' && !jobActive && !p.toml_error;
  // cancelling or archiving the paper does not stop its job (it would go on spending until it fails)
  const blockedByJob = (a: PaperUserAction) => jobActive && ASK_REASON.has(a);

  const doMark = (action: PaperUserAction, why?: string) => {
    if (readOnly) return;
    mark.mutate(
      { action, reason: why || undefined, revision: p.revision },
      {
        onSuccess: () => {
          setConfirm(null);
          setReason('');
          toast.push({ kind: 'success', message: t('web.paper.action_done', { action: label([`web.paper.action.${action}`, `papers.action.${action}`]) }) });
        },
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };
  const startWriting = (sections: string[] | null, models?: TaskModels) => {
    if (readOnly) return;
    write.mutate(
      { pid: p.id, body: { ...(sections ? { sections } : {}), ...(models ? { models } : {}) } },
      {
        onSuccess: (j) => {
          setWriting(false);
          toast.push({ kind: 'success', message: t('web.paper.write_started', { job: j.id }) });
        },
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };

  return (
    <header className="grid grid-cols-1 gap-3">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="muted font-mono">{p.id}</span>
        <PaperStatusBadge status={p.status} />
        <Badge tone="accent">{t(`web.paper.type.${p.type}`)}</Badge>
        <Badge>{label(`papers.language.${p.paper_language}`)}</Badge>
        {p.venue && <Badge tone="info" className="whitespace-normal">{venueName(p.venue)}</Badge>}
        {job && ACTIVE_JOB_STATES.includes(job.state) && <JobStateBadge state={job.state} />}
      </div>
      <h1 id="paper-title" className="text-2xl leading-tight sm:text-3xl">
        {p.title}
      </h1>
      <p className="muted flex flex-wrap gap-x-4 gap-y-1 text-xs">
        <span className="font-mono">{p.dir}</span>
        <span>
          {p.points.length > 0 ? (
            <>
              {t('web.paper.points')}{' '}
              {p.points.map((id, i) => (
                <span key={id}>
                  {i > 0 && ', '}
                  <Link to={`${base}/points/${encodeURIComponent(id)}`}>{id}</Link>
                </span>
              ))}
            </>
          ) : (
            t('web.paper.no_points')
          )}
        </span>
        <span>{t('web.paper.authors', { count: p.authors })}</span>
      </p>
      {p.status === 'submittable' && (
        <p className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.success}`} data-testid="submittable-note">
          {t('web.paper.submittable_note')}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <button type="button" className="btn btn-primary" disabled={!canWrite || write.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => setWriting(true)} aria-busy={write.isPending}>
          {p.sections_written.length > 0 ? t('web.paper.write_again') : t('web.paper.write')}
        </button>
        {actions.map((a) => (
          <button
            key={a}
            type="button"
            className={`btn ${a === 'cancel' || a === 'archive' ? 'btn-ghost' : ''}`}
            disabled={mark.isPending || blockedByJob(a) || readOnly}
            title={readOnly ? hint : undefined}
            aria-describedby={blockedByJob(a) ? `${reasonId}-job` : undefined}
            onClick={() => (ASK_REASON.has(a) ? setConfirm(a) : doMark(a))}
          >
            {label([`web.paper.action.${a}`, `papers.action.${a}`])}
          </button>
        ))}
      </div>
      {jobActive && actions.some((a) => ASK_REASON.has(a)) && (
        <p id={`${reasonId}-job`} className="muted text-xs" data-testid="job-blocks-close">
          {t('web.paper.job_blocks_close')}
          {job && (
            <>
              {' '}
              <Link to={`${base}/explore/${encodeURIComponent(job.id)}`}>{t('web.paper.job.follow')}</Link>
            </>
          )}
        </p>
      )}
      <p className="muted text-xs">{t('web.paper.write_hint')}</p>
      <WriteDialog paper={p} open={writing} busy={write.isPending} onClose={() => setWriting(false)} onStart={startWriting} />
      <Dialog
        open={confirm !== null}
        onClose={() => setConfirm(null)}
        title={confirm ? t('web.paper.confirm_action', { action: label([`web.paper.action.${confirm}`, `papers.action.${confirm}`]), id: p.id }) : ''}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setConfirm(null)}>
              {t('common.cancel')}
            </button>
            <button type="button" className="btn btn-danger" disabled={mark.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => confirm && doMark(confirm, reason.trim())}>
              {confirm ? label([`web.paper.action.${confirm}`, `papers.action.${confirm}`]) : ''}
            </button>
          </>
        }
      >
        <p className="mb-3 text-sm">{confirm === 'cancel' ? t('web.paper.cancel_body') : t('web.paper.archive_body')}</p>
        <label className="label" htmlFor={reasonId}>
          {t('web.paper.reason_optional')}
        </label>
        <textarea id={reasonId} className="input" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={2000} rows={2} />
      </Dialog>
    </header>
  );
}

/**
 * Which sections the writing job writes. A first run writes them all (after the outline); a later run
 * replaces every ticked file with a revised one, so nothing is ticked by default.
 */
function WriteDialog({
  paper: p,
  open,
  busy,
  onClose,
  onStart,
}: {
  paper: PaperDetail;
  open: boolean;
  busy: boolean;
  onClose: () => void;
  /** `null`: every section (the job's default); `models`: task-level routing of the job. */
  onStart: (sections: string[] | null, models?: TaskModels) => void;
}) {
  const { t } = useT();
  const sectionLabel = useSectionLabel();
  const names = [...(p.toml?.sections ?? []), ...(p.toml?.appendix ?? [])];
  const first = p.sections_written.length === 0;
  const [picked, setPicked] = useState<Set<string> | null>(null);
  const [modelsText, setModelsText] = useState('');
  const overrides = parseModelOverrides(modelsText);
  // the defaults again each time the dialog opens (a refused start keeps the choice)
  useEffect(() => {
    if (!open) {
      setPicked(null);
      setModelsText('');
    }
  }, [open]);
  const chosen = picked ?? new Set(first ? names : []);
  const toggle = (name: string) => {
    const next = new Set(chosen);
    if (next.has(name)) next.delete(name);
    else next.add(name);
    setPicked(next);
  };
  const ordered = names.filter((n) => chosen.has(n));
  return (
    <Dialog
      open={open}
      onClose={onClose}
      title={t('web.paper.write_dialog.title', { id: p.id })}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={busy || ordered.length === 0 || Boolean(overrides.invalid)}
            aria-busy={busy}
            onClick={() => onStart(ordered.length === names.length ? null : ordered, overrides.models)}
          >
            {t('web.paper.write_dialog.start')}
          </button>
        </>
      }
    >
      <p className="mb-3 text-sm leading-relaxed" data-testid="write-dialog-note">
        {first ? t('web.paper.write_dialog.first') : t('web.paper.write_dialog.again')}
      </p>
      <fieldset>
        <legend className="label flex w-full items-center gap-2">
          {t('web.paper.write_dialog.sections')}
          <button type="button" className="btn btn-sm btn-ghost ml-auto" onClick={() => setPicked(new Set(names))}>
            {t('web.paper.write_dialog.all')}
          </button>
          <button type="button" className="btn btn-sm btn-ghost" onClick={() => setPicked(new Set())}>
            {t('web.paper.write_dialog.none')}
          </button>
        </legend>
        <ul className="grid gap-1 text-sm">
          {names.map((name) => (
            <li key={name}>
              <label className="inline-flex items-center gap-2">
                <input type="checkbox" checked={chosen.has(name)} onChange={() => toggle(name)} />
                {sectionLabel(name)}
                {p.sections_written.includes(name) && <span className="muted text-xs">({t('web.paper.write_dialog.written')})</span>}
              </label>
            </li>
          ))}
        </ul>
      </fieldset>
      {ordered.length === 0 && <p className="muted mt-2 text-xs">{t('web.paper.write_dialog.pick_one')}</p>}
      <ModelOverridesField id="write-models" value={modelsText} onChange={setModelsText} />
    </Dialog>
  );
}

// -- the paper's job --------------------------------------------------------------------------------

/** The newest writing / review job of the paper: state, phase, what the agents do, sections done. */
function PaperJob({ ws, job }: { ws: WorkspaceId; job: Job }) {
  const { t, roleLabel } = useT();
  const jobText = useJobText();
  const p = job.progress;
  const extra = (p ?? {}) as unknown as Record<string, unknown>;
  const active = ACTIVE_JOB_STATES.includes(job.state);
  const total = typeof extra.sections_total === 'number' ? extra.sections_total : null;
  const done = typeof extra.sections_done === 'number' ? extra.sections_done : null;
  const problem = jobText.problem(job);
  return (
    <section
      className={`rounded-md border px-4 py-3 text-sm ${active ? TONE_CLASSES.progress : TONE_CLASSES.neutral}`}
      aria-label={t('web.paper.job.label')}
      data-testid="paper-job"
    >
      <p className="flex flex-wrap items-center gap-2">
        <strong>{jobText.kind(job.kind)}</strong>
        <span className="font-mono text-xs">{job.id}</span>
        <JobStateBadge state={job.state} />
        {active && p?.phase && <span>{jobText.phase(p.phase)}</span>}
        {active && total !== null && done !== null && total > 0 && <span>{t('web.paper.job.sections', { done, total })}</span>}
        <Link className="ml-auto" to={`/w/${encodeURIComponent(ws)}/explore/${encodeURIComponent(job.id)}`}>
          {active ? t('web.paper.job.follow') : t('web.paper.job.report')}
        </Link>
      </p>
      {active && p && p.agents.length > 0 && job.state !== 'paused' && (
        <ul className="mt-1 grid gap-0.5 text-xs">
          {p.agents.map((a, i) => (
            <li key={`${a.role}-${i}`}>
              <span className="font-medium">{roleLabel(a.role)}</span>: {jobText.activity(a)}
            </li>
          ))}
        </ul>
      )}
      {problem && <p className="mt-1 text-xs text-red-700 dark:text-red-300">{problem}</p>}
    </section>
  );
}

// -- ready to submit ----------------------------------------------------------------------------------

/** Checklist rows of the submittable state and the gates each one stands for (docs/dev/WRITING.md §8). */
const CHECKLIST: { id: string; gates: string[] }[] = [
  { id: 'authors', gates: ['authors'] },
  { id: 'numbers', gates: ['lint_numbers'] },
  { id: 'citations', gates: ['citations', 'todos'] },
  { id: 'sources', gates: ['sources'] },
  { id: 'policy', gates: ['venue_profile_missing', 'ai_text_prohibited', 'ai_text_rewrite_future'] },
  { id: 'disclosure', gates: ['disclosure_not_placed', 'disclosure_missing'] },
  { id: 'build', gates: ['build', 'build_outdated', 'undefined_citations', 'undefined_references'] },
  { id: 'format', gates: ['pages_over_limit', 'format_unchecked', 'template_missing', 'template_invalid', 'template_language', 'template_not_ready', 'names_printed', 'not_anonymous'] },
  { id: 'review', gates: ['review_missing', 'review_blockers', 'review_outdated'] },
];
/** Gates that the user can accept one by one, with a reason. */
const ACCEPTABLE = ['names_printed', 'not_anonymous'] as const;
const KNOWN_GATES = new Set(CHECKLIST.flatMap((c) => c.gates));
/** Rows that cannot be checked while the template cannot be used. */
const NEED_TEMPLATE = new Set(['citations', 'sources', 'disclosure', 'build', 'review']);

function Checklist({
  ws,
  paper: p,
  gates,
  gatesError,
  gatesStaleError,
  onRetryGates,
  loading,
}: {
  ws: WorkspaceId;
  paper: PaperDetail;
  gates: PaperGate[] | undefined;
  gatesError: unknown;
  gatesStaleError: unknown;
  onRetryGates: () => void;
  loading: boolean;
}) {
  const tr = useT();
  const { t } = tr;
  const mark = useMarkPaper(ws, p.id);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [accepting, setAccepting] = useState<(typeof ACCEPTABLE)[number] | null>(null);
  // a submittable paper: the gates it fails now (detail); otherwise the live check (never when paper.toml is invalid)
  const known = p.toml_error ? undefined : p.status === 'submittable' && p.failing_gates ? p.failing_gates : gates;
  const failing = known ?? [];
  const other = failing.filter((g) => !KNOWN_GATES.has(g.gate));
  const can = p.actions.includes('mark_submittable') && gates !== undefined && gates.length === 0;
  // nothing fails, and still it cannot be marked: what comes first
  const first = { draft: 'outline', outline_pending: 'outline', outline_confirmed: 'build', drafting: 'build', reviewing: 'review' }[p.status as string];
  const noTemplate = failing.some((g) => g.gate.startsWith('template_'));
  // nobody compared the pages with a limit: this never blocks, but it is never shown as passed either
  const notCompared = (f: PaperDetail['format']) => (f?.state === 'not_compared' ? formatSentence(tr, f) : '');
  const MARKS = {
    passed: ['✓', 'text-emerald-700 dark:text-emerald-400'],
    failed: ['✗', 'text-red-700 dark:text-red-400'],
    not_compared: ['–', 'muted'],
    not_checked: ['–', 'muted'],
  } as const;
  return (
    <Section title={t('web.paper.gates.title')} id="paper-gates">
      <p className="mb-3 text-xs leading-relaxed">{t('web.paper.gates.intro')}</p>
      {gatesStaleError ? <NotCurrentNotice error={gatesStaleError} onRetry={onRetryGates} className="mb-3" /> : null}
      {gatesError ? (
        <ErrorState error={gatesError} onRetry={onRetryGates} />
      ) : loading && gates === undefined ? (
        <Loading />
      ) : known === undefined ? (
        // not checked (paper.toml is invalid): never show the rows as passed
        <p className="muted text-sm" data-testid="gates-unavailable">
          {t('web.paper.gates.unavailable')}
        </p>
      ) : (
        <ul className="grid gap-2 text-sm" aria-label={t('web.paper.gates.title')}>
          {CHECKLIST.map((row) => {
            const fails = failing.filter((g) => row.gates.includes(g.gate));
            const ok = fails.length === 0;
            const format = row.id === 'format';
            const state = !ok ? 'failed' : noTemplate && NEED_TEMPLATE.has(row.id) ? 'not_checked' : format && p.format?.state !== 'passed' ? 'not_compared' : 'passed';
            const note =
              state === 'not_checked'
                ? t('web.paper.gates.needs_template')
                : format
                  ? p.format
                    ? formatSentence(tr, p.format)
                    : t('web.paper.format.not_built')
                  : t(`web.paper.gates.${row.id}_hint`);
            return (
              <li key={row.id} className="flex gap-2" data-testid={`gate-${row.id}`} data-ok={ok} data-state={state}>
                <span aria-hidden="true" className={`w-3 shrink-0 text-center ${MARKS[state][1]}`}>
                  {MARKS[state][0]}
                </span>
                <div className="min-w-0">
                  <p className="font-medium">
                    {t(`web.paper.gates.${row.id}`)}
                    <span className="sr-only"> — {t(`web.paper.gates.${state}`)}</span>
                  </p>
                  {ok ? (
                    <p className="muted text-xs">{note}</p>
                  ) : (
                    <ul className="text-xs text-red-700 dark:text-red-300">
                      {fails.map((g) => {
                        const own = ACCEPTABLE.find((a) => a === g.gate);
                        return (
                          <li key={g.gate}>
                            {gateText(tr, g)}
                            {own && (
                              <button
                                type="button"
                                className="btn btn-sm ml-2"
                                disabled={readOnly}
                                title={readOnly ? hint : undefined}
                                onClick={() => setAccepting(own)}
                              >
                                {t('web.paper.gates.accept')}
                              </button>
                            )}
                          </li>
                        );
                      })}
                    </ul>
                  )}
                </div>
              </li>
            );
          })}
          {other.map((g) => (
            <li key={g.gate} className="flex gap-2 text-xs text-red-700 dark:text-red-300">
              <span aria-hidden="true">✗</span>
              {gateText(tr, g)}
            </li>
          ))}
        </ul>
      )}
      {known !== undefined && p.status !== 'submittable' && notCompared(p.format) && (
        <p className="mt-4 text-xs" data-testid="mark-not-compared">
          {notCompared(p.format)}
        </p>
      )}
      {first && gates?.length === 0 && !p.toml_error && (
        <p className="mt-4 text-sm" data-testid="mark-first">
          {t('web.paper.gates.mark_first', { status: first })}
        </p>
      )}
      {p.status !== 'submittable' && (
        <button
          type="button"
          className="btn btn-primary btn-sm mt-4"
          disabled={!can || mark.isPending || readOnly}
          title={readOnly ? hint : undefined}
          onClick={() =>
            mark.mutate(
              { action: 'mark_submittable', revision: p.revision },
              {
                onSuccess: (paper) =>
                  toast.push({ kind: 'success', message: [t('web.paper.gates.marked'), notCompared(paper.format)].filter(Boolean).join(' ') }),
                onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
              },
            )
          }
        >
          {t('web.paper.gates.mark')}
        </button>
      )}
      <p className="muted mt-2 text-xs">{t('web.paper.gates.note')}</p>
      {accepting && <AcceptFormatDialog ws={ws} paper={p} gate={accepting} onClose={() => setAccepting(null)} />}
    </Section>
  );
}

// -- timeline -----------------------------------------------------------------------------------------

function actorText(actor: EventActor, { t, roleLabel }: Translator): string {
  if (actor.kind === 'user') return t('common.actor.user');
  if (actor.kind === 'agent') return t('common.actor.agent', { name: roleLabel(actor.id) });
  return t('common.actor.system');
}

/** A status change's reason: Orange's own reasons are codes (`papers.status_reason.<code>`), a user's are text. */
function reasonText(tr: Translator, h: PaperHistoryEntry): string | null {
  const reason = h.data.reason;
  if (typeof reason !== 'string' || !reason || h.data.cause) return null; // with a cause the entry itself says why
  return (h.actor.kind !== 'user' && tr.tryT(`papers.status_reason.${reason}`)) || reason;
}

function Timeline({ paper }: { paper: PaperDetail }) {
  const tr = useT();
  const { t, formatDate } = tr;
  const sectionLabel = useSectionLabel();
  const items = [...(paper.history ?? [])].reverse();
  return (
    <Section title={t('web.paper.timeline.title')} id="paper-timeline">
      {items.length === 0 ? (
        <EmptyState>{t('web.paper.timeline.empty')}</EmptyState>
      ) : (
        <ol className="relative ml-2 max-h-[36rem] overflow-y-auto border-l border-stone-200 dark:border-stone-700" data-testid="paper-timeline">
          {items.map((h) => (
            <li key={h.seq} className="mb-3 ml-4 last:mb-0">
              <span className="absolute -left-1.5 mt-1.5 h-3 w-3 rounded-full border-2 border-white bg-accent-500 dark:border-stone-900" aria-hidden="true" />
              <time className="muted block text-xs" dateTime={h.ts}>
                {formatDate(h.ts)}
              </time>
              <p className="text-sm">
                {historyText(tr, h, sectionLabel)}
                <span className="muted"> · {actorText(h.actor, tr)}</span>
              </p>
              {reasonText(tr, h) && <p className="muted text-xs">{t('web.paper.timeline.reason', { reason: reasonText(tr, h) })}</p>}
            </li>
          ))}
        </ol>
      )}
    </Section>
  );
}
