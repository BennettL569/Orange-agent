import { lazy, Suspense, useId, useState } from 'react';
import { Link } from 'react-router';
import { ApiError, type BuildIssue, type CiteReport, type LintReport, type PaperDetail, type WorkspaceId } from '@orange/sdk';
import {
  useBuildPaper,
  useCiteCheckPaper,
  useLintPaper,
  usePaperAiUse,
  usePaperBuildLog,
  usePaperOutline,
  usePaperOutlineAction,
  usePaperSection,
  usePaperSections,
  useReferenceDecision,
  useReferenceProposals,
  useReferencesFromPoints,
  useSavePaperOutline,
} from '../api/hooks';
import { usePaperValues } from '../api/runsHooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { citeText, issueText, lintText, useSectionLabel, where } from '../lib/paperText';
import { LatexWithValues } from './PaperValues';
import { safeHttpUrl } from '../lib/safeUrl';
import { useClient } from '../services';
import { FromPointsResult, RetractionSummary } from './ReferenceParts';
import { useToast } from './Toasts';
import { Badge, EmptyState, ErrorState, Loading, Section, TONE_CLASSES, useErrorText } from './ui';

const Markdown = lazy(() => import('./Markdown'));

/** Read-only source text (LaTeX, TeX log): monospace, scrollable, never interpreted. */
function SourceBlock({ text, label }: { text: string; label: string }) {
  return (
    <pre
      className="mt-2 max-h-96 overflow-auto rounded-md border border-stone-200 bg-stone-50 p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap dark:border-stone-700 dark:bg-stone-900"
      aria-label={label}
      tabIndex={0}
    >
      {text}
    </pre>
  );
}

// -- outline ----------------------------------------------------------------------------------------

/**
 * The outline (`outline.md`): confirm it, ask the writing job for changes (its blocking question,
 * also in the inbox), or edit the text yourself before confirming. No section is written before the
 * outline is confirmed. The untouched scaffold is nothing to confirm (the server refuses it too), and
 * while the paper's job is running without a question open (it is drafting the outline) the text is
 * neither confirmed nor edited here (the job keeps an edit saved meanwhile and starts the outliner
 * again, which costs a call). A paused job makes no call: its outline can be confirmed or edited.
 */
export function OutlinePanel({ ws, paper, jobRunning }: { ws: WorkspaceId; paper: PaperDetail; jobRunning: boolean }) {
  const { t } = useT();
  const outline = usePaperOutline(ws, paper.id);
  const action = usePaperOutlineAction(ws, paper.id);
  const save = useSavePaperOutline(ws, paper.id);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [note, setNote] = useState('');
  const [asking, setAsking] = useState(false);
  const [draft, setDraft] = useState<{ text: string; sha256: string } | null>(null);
  const ids = { note: useId(), edit: useId() };
  const base = `/w/${encodeURIComponent(ws)}`;

  if (outline.isPending) return <Section title={t('web.paper.outline.title')}><Loading /></Section>;
  if (outline.isError)
    return (
      <Section title={t('web.paper.outline.title')}>
        <ErrorState error={outline.error} onRetry={() => void outline.refetch()} />
      </Section>
    );
  const o = outline.data;
  const pending = o.status === 'draft' || o.status === 'outline_pending';
  const empty = !o.markdown.trim();
  const scaffold = Boolean(o.scaffold) && !empty;
  // the job is drafting (or about to draft) the outline: nothing waits for the user yet
  const outlining = pending && jobRunning && !o.question_id;
  const run = (body: { action: 'confirm' | 'revise'; note?: string }) => {
    if (readOnly) return;
    action.mutate(body, {
      onSuccess: () => {
        setAsking(false);
        setNote('');
        toast.push({ kind: 'success', message: t(body.action === 'confirm' ? 'web.paper.outline.confirmed_toast' : 'web.paper.outline.revise_toast') });
      },
      onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
    });
  };
  const saveDraft = () => {
    if (!draft || readOnly) return;
    save.mutate(
      { markdown: draft.text, sha256: draft.sha256 },
      {
        onSuccess: () => {
          setDraft(null);
          toast.push({ kind: 'success', message: t('web.paper.outline.saved') });
        },
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };

  return (
    <Section
      title={t('web.paper.outline.title')}
      id="paper-outline"
      actions={
        o.confirmed ? (
          <Badge tone="success">{t('web.paper.outline.state_confirmed')}</Badge>
        ) : outlining ? (
          <Badge tone="info">{t('web.paper.outline.state_writing')}</Badge>
        ) : empty || scaffold ? (
          <Badge>{t('web.paper.outline.state_none')}</Badge>
        ) : (
          <Badge tone="warning">{t('web.paper.outline.state_pending')}</Badge>
        )
      }
    >
      {o.question_id && (
        <p className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="outline-question">
          {t('web.paper.outline.question', { id: o.question_id })}{' '}
          <Link to={`${base}/inbox#${encodeURIComponent(o.question_id)}`}>{t('web.paper.outline.open_inbox')}</Link>
        </p>
      )}
      {outlining && (
        <p className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.progress}`} data-testid="outline-writing">
          {t('web.paper.outline.job_busy')}
        </p>
      )}
      {scaffold && !outlining && pending && !draft && (
        <p className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.info}`} data-testid="outline-scaffold">
          {t('web.paper.outline.scaffold', { file: o.file })}
        </p>
      )}
      {draft ? (
        <div>
          <label className="label" htmlFor={ids.edit}>
            {t('web.paper.outline.edit_label', { file: o.file })}
          </label>
          <textarea
            id={ids.edit}
            className="input min-h-72 font-mono text-xs"
            value={draft.text}
            onChange={(e) => setDraft({ ...draft, text: e.target.value })}
            aria-describedby={`${ids.edit}-hint`}
          />
          <p id={`${ids.edit}-hint`} className="muted mt-1 text-xs">
            {t('web.paper.outline.edit_hint')}
          </p>
          <div className="mt-2 flex gap-2">
            <button type="button" className="btn btn-primary btn-sm" onClick={saveDraft} disabled={save.isPending || outlining || readOnly} title={readOnly ? hint : undefined} aria-busy={save.isPending}>
              {t('web.paper.outline.save')}
            </button>
            <button type="button" className="btn btn-sm" onClick={() => setDraft(null)}>
              {t('common.cancel')}
            </button>
          </div>
        </div>
      ) : empty ? (
        <EmptyState>{t('web.paper.outline.none')}</EmptyState>
      ) : (
        <div className="max-h-[32rem] overflow-auto rounded-md border border-stone-200 p-3 dark:border-stone-700" data-testid="outline-text">
          <Suspense fallback={<Loading />}>
            <Markdown>{o.markdown}</Markdown>
          </Suspense>
        </div>
      )}
      {pending && !draft && !outlining && (
        <div className="mt-3 flex flex-wrap gap-2">
          {!empty && !scaffold && (
            <button type="button" className="btn btn-primary btn-sm" onClick={() => run({ action: 'confirm' })} disabled={action.isPending || readOnly} title={readOnly ? hint : undefined}>
              {t('web.paper.outline.confirm')}
            </button>
          )}
          {o.question_id && (
            <button type="button" className="btn btn-sm" aria-expanded={asking} onClick={() => setAsking((v) => !v)} disabled={readOnly} title={readOnly ? hint : undefined}>
              {t('web.paper.outline.ask_changes')}
            </button>
          )}
          <button type="button" className="btn btn-sm btn-ghost" onClick={() => setDraft({ text: o.markdown, sha256: o.sha256 })} disabled={readOnly} title={readOnly ? hint : undefined}>
            {t('web.paper.outline.edit')}
          </button>
        </div>
      )}
      {asking && o.question_id && (
        <form
          className="mt-3"
          onSubmit={(e) => {
            e.preventDefault();
            if (note.trim()) run({ action: 'revise', note: note.trim() });
          }}
        >
          <label className="label" htmlFor={ids.note}>
            {t('web.paper.outline.changes_label')}
          </label>
          <textarea id={ids.note} className="input min-h-20" value={note} onChange={(e) => setNote(e.target.value)} maxLength={4000} required />
          <button type="submit" className="btn btn-sm mt-2" disabled={!note.trim() || action.isPending || readOnly} title={readOnly ? hint : undefined}>
            {t('web.paper.outline.send_changes')}
          </button>
        </form>
      )}
      <p className="muted mt-3 text-xs">{o.confirmed ? t('web.paper.outline.after_confirm', { file: o.file }) : t('web.paper.outline.hint')}</p>
    </Section>
  );
}

// -- sections ---------------------------------------------------------------------------------------

/** The section files (read-only LaTeX source; the user edits them in the paper folder). */
export function SectionsPanel({ ws, paper }: { ws: WorkspaceId; paper: PaperDetail }) {
  const { t } = useT();
  const sections = usePaperSections(ws, paper.id);
  const sectionLabel = useSectionLabel();
  const [open, setOpen] = useState<string | null>(null);
  return (
    <Section title={t('web.paper.sections.title')} id="paper-sections">
      {sections.isPending ? (
        <Loading />
      ) : sections.isError ? (
        <ErrorState error={sections.error} onRetry={() => void sections.refetch()} />
      ) : sections.data.length === 0 ? (
        <EmptyState>{t('web.paper.sections.none')}</EmptyState>
      ) : (
        <ul className="grid gap-2">
          {sections.data.map((s) => (
            <li key={s.name} className="rounded-md border border-stone-200 px-3 py-2 text-sm dark:border-stone-700" data-testid={`section-${s.name}`}>
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-medium">{sectionLabel(s.name)}</span>
                <span className="muted font-mono text-xs">{s.file}</span>
                {s.kind === 'appendix' && <Badge>{t('web.paper.sections.appendix')}</Badge>}
                {s.written_by_orange && <Badge tone="violet">{t('web.paper.sections.by_orange')}</Badge>}
                {s.link ? (
                  <Badge tone="danger">{t('web.paper.sections.link')}</Badge>
                ) : (
                  !s.exists && <Badge tone="warning">{t('web.paper.sections.missing')}</Badge>
                )}
                {s.exists && (
                  <button
                    type="button"
                    className="btn btn-sm btn-ghost ml-auto"
                    aria-expanded={open === s.name}
                    onClick={() => setOpen((cur) => (cur === s.name ? null : s.name))}
                  >
                    {open === s.name ? t('web.paper.sections.hide') : t('web.paper.sections.show')}
                  </button>
                )}
              </div>
              {s.link && <p className="muted mt-1 text-xs">{t('web.paper.sections.link_hint')}</p>}
              {open === s.name && <SectionSource ws={ws} pid={paper.id} name={s.name} />}
            </li>
          ))}
        </ul>
      )}
      <p className="muted mt-3 text-xs">{t('web.paper.sections.read_only', { dir: paper.dir })}</p>
    </Section>
  );
}

function SectionSource({ ws, pid, name }: { ws: WorkspaceId; pid: string; name: string }) {
  const { t } = useT();
  const source = usePaperSection(ws, pid, name, true);
  const values = usePaperValues(ws, pid);
  if (source.isPending) return <Loading />;
  if (source.isError) return <ErrorState error={source.error} onRetry={() => void source.refetch()} />;
  return (
    <>
      <pre
        className="mt-2 max-h-96 overflow-auto rounded-md border border-stone-200 bg-stone-50 p-3 font-mono text-xs leading-relaxed whitespace-pre-wrap dark:border-stone-700 dark:bg-stone-900"
        aria-label={t('web.paper.sections.source_label', { name })}
        tabIndex={0}
      >
        <LatexWithValues ws={ws} text={source.data.text} values={values.data} error={values.error} />
      </pre>
      {source.data.truncated && <p className="muted mt-1 text-xs">{t('web.paper.sections.truncated')}</p>}
    </>
  );
}

// -- build ------------------------------------------------------------------------------------------

export function IssueList({ issues, label }: { issues: BuildIssue[]; label: string }) {
  const tr = useT();
  if (issues.length === 0) return null;
  return (
    <ul className="mt-2 grid gap-1 text-xs" aria-label={label}>
      {issues.map((i, n) => (
        <li
          key={`${i.code}-${i.file ?? ''}-${i.line ?? ''}-${n}`}
          className={`rounded border px-2 py-1 ${i.severity === 'error' ? TONE_CLASSES.danger : TONE_CLASSES.warning}`}
        >
          {where(i) && <span className="font-mono">{where(i)}: </span>}
          {issueText(tr, i)}
        </li>
      ))}
    </ul>
  );
}

/** The safe build: last result with its errors (file and line), "Build PDF", the TeX log, the PDF. */
export function BuildPanel({ ws, paper, canBuild }: { ws: WorkspaceId; paper: PaperDetail; canBuild: boolean }) {
  const { t, label, formatDate, formatNumber } = useT();
  const client = useClient();
  const build = useBuildPaper(ws, paper.id);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  const [showLog, setShowLog] = useState(false);
  const [showPdf, setShowPdf] = useState(false);
  const log = usePaperBuildLog(ws, paper.id, showLog);
  const last = paper.last_build;
  const issues = last?.issues ?? [];
  const errors = issues.filter((i) => i.severity === 'error');
  const warnings = issues.filter((i) => i.severity === 'warning');
  const hasPdf = Boolean(last?.ok && paper.files['build/main.pdf']);
  const result = build.data;
  return (
    <Section
      title={t('web.paper.build.title')}
      id="paper-build"
      actions={
        <div className="flex flex-wrap items-center gap-2">
          {hasPdf && (
            <>
              <button type="button" className="btn btn-sm" aria-expanded={showPdf} onClick={() => setShowPdf((v) => !v)} data-testid="pdf-preview-toggle">
                {showPdf ? t('web.paper.preview.hide') : t('web.paper.preview.toggle')}
              </button>
              <a className="btn btn-sm" href={client.paperPdfUrl(ws, paper.id, { inline: true })} target="_blank" rel="noopener noreferrer" data-testid="pdf-open-tab">
                {t('web.paper.preview.open')}
              </a>
              <a className="btn btn-sm" href={client.paperPdfUrl(ws, paper.id)} download={`${paper.id}.pdf`} data-testid="pdf-link">
                {t('web.paper.build.download')}
              </a>
            </>
          )}
          <button type="button" className="btn btn-primary btn-sm" disabled={!canBuild || build.isPending || readOnly} title={readOnly ? hint : undefined} aria-busy={build.isPending} onClick={() => build.mutate()}>
            {build.isPending ? t('web.paper.build.building') : t('web.paper.build.run')}
          </button>
        </div>
      }
    >
      {hasPdf && showPdf && (
        <div className="mb-3" data-testid="pdf-preview">
          <iframe
            title={t('web.paper.preview.title', { id: paper.id })}
            src={client.paperPdfUrl(ws, paper.id, { inline: true, v: last?.pdf_sha256 ?? last?.at ?? undefined })}
            className="h-[75vh] w-full rounded-md border border-stone-200 dark:border-stone-700"
          />
          <p className="muted mt-1 text-xs">{t('web.paper.preview.hint')}</p>
        </div>
      )}
      {build.isError && (
        <p role="alert" className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
          {errorText(build.error)}
        </p>
      )}
      {result && !result.ok && result.timed_out && (
        <p role="alert" className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
          {t('web.paper.build.timed_out')}
        </p>
      )}
      {!last ? (
        <EmptyState>{t('web.paper.build.never')}</EmptyState>
      ) : (
        <div className="grid min-w-0 grid-cols-1 gap-2 text-sm" data-testid="build-summary">
          <p className="flex flex-wrap items-center gap-2">
            {last.ok ? (
              <Badge tone="success">{t('web.paper.build.ok', { pages: last.pages ?? 0 })}</Badge>
            ) : (
              <Badge tone="danger">{t('web.paper.build.failed', { stage: label([`web.paper.build.stage.${last.stage}`]) })}</Badge>
            )}
            {last.at && <span className="muted text-xs">{formatDate(last.at)}</span>}
            {last.duration_ms != null && (
              <span className="muted text-xs">{t('web.paper.build.duration', { seconds: formatNumber(last.duration_ms / 1000, { maximumFractionDigits: 1 }) })}</span>
            )}
          </p>
          {(last.program || last.engine) && (
            <p className="muted text-xs">
              {t('web.paper.build.engine', {
                engine: last.engine ? label([`papers.engine.${last.engine}`]) : '—',
                program: last.program ?? '—',
                bibliography: last.bibliography ?? '—',
              })}
            </p>
          )}
          <p className="text-xs">
            {t('web.paper.build.counts', { errors: last.errors, warnings: last.warnings })}
            {(last.undefined_citations > 0 || last.undefined_references > 0) && (
              <span className="ml-2 text-red-700 dark:text-red-300">
                {t('web.paper.build.undefined', { citations: last.undefined_citations, references: last.undefined_references })}
              </span>
            )}
          </p>
          <IssueList issues={errors} label={t('web.paper.build.errors')} />
          <IssueList issues={warnings} label={t('web.paper.build.warnings')} />
          {(errors.length < last.errors || warnings.length < last.warnings) && (
            <p className="muted text-xs">{t('web.paper.build.more', { shown: errors.length + warnings.length, total: last.errors + last.warnings, id: paper.id })}</p>
          )}
        </div>
      )}
      <div className="mt-3">
        <button type="button" className="btn btn-sm btn-ghost" aria-expanded={showLog} onClick={() => setShowLog((v) => !v)}>
          {showLog ? t('web.paper.build.hide_log') : t('web.paper.build.show_log')}
        </button>
        {showLog &&
          (log.isPending ? (
            <Loading />
          ) : log.isError ? (
            <ErrorState error={log.error} onRetry={() => void log.refetch()} />
          ) : log.data.running ? (
            <p className="muted mt-2 text-sm" data-testid="build-log-running">
              {t('web.paper.build.log_running')}
            </p>
          ) : log.data.log === null ? (
            <p className="muted mt-2 text-sm">{t('web.paper.build.no_log')}</p>
          ) : (
            <>
              {log.data.truncated && <p className="muted mt-2 text-xs">{t('web.paper.build.log_truncated', { file: log.data.file })}</p>}
              <SourceBlock text={log.data.log} label={t('web.paper.build.log_label')} />
            </>
          ))}
      </div>
      <p className="muted mt-3 text-xs">{t('web.paper.build.hint')}</p>
    </Section>
  );
}

// -- checks: lint-numbers and the citation gate -----------------------------------------------------

/** lint-numbers and the citation gate with every finding's location (both run on request). */
export function ChecksPanel({ ws, paper }: { ws: WorkspaceId; paper: PaperDetail }) {
  const tr = useT();
  const { t, formatDate } = tr;
  const lint = useLintPaper(ws, paper.id);
  const cite = useCiteCheckPaper(ws, paper.id);
  const errorText = useErrorText();
  const lastLint = paper.last_lint;
  const lastCite = paper.last_cite_check;
  return (
    <Section
      title={t('web.paper.checks.title')}
      id="paper-checks"
      actions={
        <div className="flex gap-2">
          <button type="button" className="btn btn-sm" onClick={() => lint.mutate()} disabled={lint.isPending} aria-busy={lint.isPending}>
            {t('web.paper.checks.run_lint')}
          </button>
          <button type="button" className="btn btn-sm" onClick={() => cite.mutate()} disabled={cite.isPending} aria-busy={cite.isPending}>
            {t('web.paper.checks.run_cite')}
          </button>
        </div>
      }
    >
      <p className="text-sm">{t('web.paper.checks.intro')}</p>
      <ul className="muted mt-2 grid gap-1 text-xs">
        <li>
          {lastLint
            ? t('web.paper.checks.last_lint', { findings: lastLint.findings ?? 0, raw: lastLint.raw_numbers ?? 0, time: lastLint.at ? formatDate(lastLint.at) : '—' })
            : t('web.paper.checks.lint_never')}
        </li>
        <li>
          {lastCite
            ? t('web.paper.checks.last_cite', {
                errors: lastCite.errors ?? 0,
                warnings: lastCite.warnings ?? 0,
                todos: lastCite.todos ?? 0,
                time: lastCite.at ? formatDate(lastCite.at) : '—',
              })
            : t('web.paper.checks.cite_never')}
        </li>
      </ul>
      {lint.isError && <p role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>{errorText(lint.error)}</p>}
      {lint.data && <LintResult report={lint.data} />}
      {cite.isError && <p role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>{errorText(cite.error)}</p>}
      {cite.data && <CiteResult report={cite.data} />}
    </Section>
  );
}

function LintResult({ report }: { report: LintReport }) {
  const tr = useT();
  const { t } = tr;
  return (
    <div className="mt-3" data-testid="lint-result">
      <p className={`text-sm font-medium ${report.ok ? 'text-emerald-700 dark:text-emerald-300' : 'text-red-700 dark:text-red-300'}`}>
        {report.ok ? t('web.paper.checks.lint_ok', { files: report.files.length }) : t('web.paper.checks.lint_found', { count: report.findings.length, files: report.files.length })}
      </p>
      {report.findings.length > 0 && (
        <ul className="mt-2 grid gap-1 text-xs" aria-label={t('web.paper.checks.lint_findings')}>
          {report.findings.map((f, i) => (
            <li key={`${f.file}-${f.line}-${f.column}-${i}`} className={`rounded border px-2 py-1 ${TONE_CLASSES.danger}`}>
              <span className="font-mono">{where(f)}: </span>
              {lintText(tr, f)}
            </li>
          ))}
        </ul>
      )}
      {report.raw.length > 0 && (
        <details className="mt-2 text-xs">
          <summary className="cursor-pointer">{t('web.paper.checks.raw', { count: report.raw.length })}</summary>
          <ul className="mt-1 grid gap-1">
            {report.raw.map((r, i) => (
              <li key={`${r.file}-${r.line}-${i}`}>
                <span className="font-mono">{where(r)}</span>: {r.text}
              </li>
            ))}
          </ul>
        </details>
      )}
    </div>
  );
}

const CITE_TONE = { error: TONE_CLASSES.danger, warning: TONE_CLASSES.warning, todo: TONE_CLASSES.info } as const;

function CiteResult({ report }: { report: CiteReport }) {
  const tr = useT();
  const { t } = tr;
  return (
    <div className="mt-3" data-testid="cite-result">
      <p className={`text-sm font-medium ${report.errors === 0 ? 'text-emerald-700 dark:text-emerald-300' : 'text-red-700 dark:text-red-300'}`}>
        {t('web.paper.checks.cite_summary', { cited: report.cited.length, errors: report.errors, warnings: report.warnings, todos: report.todos })}
      </p>
      {(report.retractions || report.retractions_error) && (
        <div className="mt-2">
          <RetractionSummary report={report.retractions} error={report.retractions_error} />
        </div>
      )}
      {report.findings.length > 0 && (
        <ul className="mt-2 grid gap-1 text-xs" aria-label={t('web.paper.checks.cite_findings')}>
          {report.findings.map((f, i) => (
            <li key={`${f.file}-${f.line}-${f.column}-${i}`} className={`rounded border px-2 py-1 ${CITE_TONE[f.severity] ?? TONE_CLASSES.neutral}`}>
              <span className="font-mono">{where(f)}: </span>
              {citeText(tr, f)}
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

// -- proposed references ----------------------------------------------------------------------------

/** Verified works the writing job found for missing citations: nothing is cited before the user accepts one. */
export function ReferencesPanel({ ws, paper }: { ws: WorkspaceId; paper: PaperDetail }) {
  const { t } = useT();
  const proposals = useReferenceProposals(ws, paper.id);
  const decide = useReferenceDecision(ws, paper.id);
  const toast = useToast();
  const errorText = useErrorText();
  const sectionLabel = useSectionLabel();
  const accepted = paper.reference_proposals.filter((p) => p.status === 'accepted');
  const fromPoints = useReferencesFromPoints(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const base = `/w/${encodeURIComponent(ws)}`;
  const run = (rid: string, accept: boolean, candidate?: number) => {
    if (readOnly) return;
    decide.mutate(
      { rid, accept, candidate },
      {
        onSuccess: (res) =>
          toast.push({
            kind: 'success',
            message: accept && res.citekey ? t('web.paper.refs.accepted', { id: rid, citekey: res.citekey }) : t('web.paper.refs.dismissed', { id: rid }),
          }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };
  return (
    <Section title={t('web.paper.refs.title')} id="paper-refs">
      <p className="mb-3 text-xs leading-relaxed">{t('web.paper.refs.intro')}</p>
      {paper.points.length > 0 && (
        <div className="mb-3 rounded-md border border-stone-200 px-3 py-2 text-sm dark:border-stone-700" data-testid="paper-refs-from-points">
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className="btn btn-sm"
              disabled={fromPoints.isPending || readOnly}
              title={readOnly ? hint : undefined}
              aria-busy={fromPoints.isPending}
              onClick={() => fromPoints.mutate(paper.points.slice(0, 20))}
            >
              {fromPoints.isPending ? t('web.references.points.running') : t('web.paper.refs.from_points')}
            </button>
            <Link to={`${base}/references`} className="text-xs">
              {t('web.paper.refs.library_link')}
            </Link>
          </div>
          <p className="muted mt-1 text-xs">{t('web.paper.refs.from_points_hint', { ids: paper.points.join(', ') })}</p>
          {fromPoints.isError && (
            <p role="alert" className={`mt-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
              {errorText(fromPoints.error)}
            </p>
          )}
          {fromPoints.data && <FromPointsResult items={fromPoints.data} />}
        </div>
      )}
      {proposals.isPending ? (
        <Loading />
      ) : proposals.isError ? (
        <ErrorState error={proposals.error} onRetry={() => void proposals.refetch()} />
      ) : proposals.data.length === 0 ? (
        <EmptyState>{t('web.paper.refs.none')}</EmptyState>
      ) : (
        <ul className="grid gap-3">
          {proposals.data.map((p) => (
            <li key={p.id} className="rounded-md border border-stone-200 px-3 py-2 text-sm dark:border-stone-700" data-testid={`proposal-${p.id}`}>
              <div className="flex flex-wrap items-center gap-2">
                <span className="font-mono text-xs">{p.id}</span>
                {p.section && <Badge>{sectionLabel(p.section)}</Badge>}
                <button type="button" className="btn btn-sm btn-ghost ml-auto" disabled={decide.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => run(p.id, false)}>
                  {t('web.paper.refs.dismiss')}
                </button>
              </div>
              <p className="mt-1 font-medium">{p.description}</p>
              {p.reason && <p className="muted text-xs">{t('web.paper.refs.reason', { reason: p.reason })}</p>}
              <ol className="mt-2 grid gap-2">
                {p.candidates.map((c, i) => {
                  const href = c.doi ? safeHttpUrl(`https://doi.org/${c.doi}`) : c.arxiv ? safeHttpUrl(`https://arxiv.org/abs/${c.arxiv}`) : null;
                  return (
                    <li key={`${c.key}-${i}`} className="flex flex-wrap items-start gap-2 rounded bg-stone-50 px-2 py-1.5 dark:bg-stone-800/50">
                      <div className="min-w-0 flex-1">
                        <div className="font-medium">{href ? <a href={href} target="_blank" rel="noopener noreferrer">{c.title}</a> : c.title}</div>
                        <div className="muted text-xs">{[(c.authors ?? []).join(', '), c.venue, c.year].filter(Boolean).join(' · ')}</div>
                        <Badge tone="success">✓ {t('web.paper.refs.verified')}</Badge>
                      </div>
                      <button
                        type="button"
                        className="btn btn-sm"
                        disabled={decide.isPending || readOnly}
                        title={readOnly ? hint : undefined}
                        onClick={() => run(p.id, true, i + 1)}
                        aria-label={t('web.paper.refs.accept_aria', { id: p.id, n: i + 1 })}
                      >
                        {t('web.paper.refs.accept')}
                      </button>
                    </li>
                  );
                })}
              </ol>
            </li>
          ))}
        </ul>
      )}
      {accepted.length > 0 && (
        <p className="muted mt-3 text-xs">{t('web.paper.refs.accepted_list', { keys: accepted.map((p) => p.citekey ?? p.id).join(', ') })}</p>
      )}
    </Section>
  );
}

// -- AI use and disclosure --------------------------------------------------------------------------

/** The AI-use ledger (`ai-use.jsonl`) and the statement the next build typesets. */
export function AiUsePanel({ ws, paper }: { ws: WorkspaceId; paper: PaperDetail }) {
  const { t, label } = useT();
  const view = usePaperAiUse(ws, paper.id);
  return (
    <Section title={t('web.paper.ai.title')} id="paper-ai-use">
      {view.isPending ? (
        <Loading />
      ) : view.isError ? (
        <ErrorState error={view.error} onRetry={() => void view.refetch()} />
      ) : (
        <div className="grid min-w-0 grid-cols-1 gap-3 text-sm">
          {view.data.disclosure ? (
            <div data-testid="disclosure">
              <p className="label">{t('web.paper.ai.statement')}</p>
              {view.data.disclosure.needs_statement ? (
                <p className={`rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`}>{t('web.paper.ai.needs_statement')}</p>
              ) : view.data.disclosure.include ? (
                <blockquote className="border-l-2 border-accent-300 pl-3 leading-relaxed break-words dark:border-accent-700">{view.data.disclosure.text}</blockquote>
              ) : (
                <p className="muted text-xs">{t('web.paper.ai.not_included')}</p>
              )}
              {view.data.disclosure.include && (
                <p className="muted mt-1 text-xs">
                  {t('web.paper.ai.placement', {
                    places: view.data.disclosure.placements.map((p) => label([`web.paper.ai.place.${p}`])).join(t('web.paper.ai.list_sep')),
                  })}
                  {view.data.disclosure.required === true && ` ${t('web.paper.ai.required')}`}
                </p>
              )}
              {view.data.submission_file && <p className="muted mt-1 text-xs">{t('web.paper.ai.submission_file', { file: view.data.submission_file })}</p>}
            </div>
          ) : (
            view.data.disclosure_error && (
              <ErrorState
                error={new ApiError(422, view.data.disclosure_error.code, view.data.disclosure_error.message ?? '', view.data.disclosure_error.details ?? {})}
              />
            )
          )}
          <div>
            <p className="label">{t('web.paper.ai.ledger', { count: view.data.items.length })}</p>
            {view.data.items.length === 0 ? (
              <p className="muted text-xs">{t('web.paper.ai.empty')}</p>
            ) : (
              <div className="orange-scrollbar overflow-x-auto">
                <table className="data-table data-table-compact text-xs">
                  <thead>
                    <tr>
                      <th scope="col" className="whitespace-nowrap">{t('web.paper.ai.col.date')}</th>
                      <th scope="col">{t('web.paper.ai.col.what')}</th>
                      <th scope="col">{t('web.paper.ai.col.model')}</th>
                      <th scope="col">{t('web.paper.ai.col.prompt')}</th>
                    </tr>
                  </thead>
                  <tbody>
                    {view.data.items.map((e) => (
                      <tr key={e.id}>
                        <td className="whitespace-nowrap tabular-nums">{e.date}</td>
                        <td>
                          {label([`web.paper.ai.action.${e.action}`])} · {label([`web.paper.ai.target.${e.target}`])}{' '}
                          <span className="font-mono break-all">{e.ref}</span>
                          {e.script && <span className="muted block break-all">{t('web.paper.ai.script', { script: e.script })}</span>}
                        </td>
                        <td className="font-mono break-all">{e.model}</td>
                        <td className="font-mono break-all">{e.prompt_id ? `${e.prompt_id}${e.prompt_version ? ` v${e.prompt_version}` : ''}` : '—'}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
          {view.data.items.some((e) => e.target === 'review') && <p className="muted text-xs">{t('web.paper.ai.review_note')}</p>}
          <p className="muted text-xs">{t('web.paper.ai.hint')}</p>
        </div>
      )}
    </Section>
  );
}
