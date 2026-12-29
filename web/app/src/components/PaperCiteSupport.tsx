import { useId, useState } from 'react';
import { Link } from 'react-router';
import {
  ACTIVE_JOB_STATES,
  type CiteSupportEstimate,
  type CiteSupportItem,
  type Job,
  type PaperDetail,
  type WorkspaceId,
} from '@orange/sdk';
import { usePaperCiteSupport, useStartPaperCiteSupport } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { useJobText } from '../lib/jobText';
import { useSectionLabel } from '../lib/paperText';
import { JobStateBadge } from './domain';
import { ModelOverridesField, parseModelOverrides } from './ModelOverridesField';
import { useToast } from './Toasts';
import { Badge, EmptyState, ErrorState, Loading, Section, TONE_CLASSES, useErrorText, type Tone } from './ui';

const CLOSED = new Set(['cancelled', 'archived']);

/** Order from A2: contradicted, full-text not_found, partly_supported, weak not_found, cannot_check, supported. */
function itemGroup(item: CiteSupportItem): number {
  if (item.verdict === 'contradicted') return 0;
  if (item.verdict === 'not_found') return item.weak_reason ? 3 : 1;
  if (item.verdict === 'partly_supported') return 2;
  if (item.verdict === 'cannot_check') return 4;
  return 5;
}

function compareItems(a: CiteSupportItem, b: CiteSupportItem): number {
  const g = itemGroup(a) - itemGroup(b);
  if (g !== 0) return g;
  const f = a.file.localeCompare(b.file);
  if (f !== 0) return f;
  if (a.line !== b.line) return a.line - b.line;
  const c = a.citekey.localeCompare(b.citekey);
  if (c !== 0) return c;
  return a.id.localeCompare(b.id);
}

/** Weak `not_found` stays neutral — never an error colour. */
function verdictTone(item: CiteSupportItem): Tone {
  if (item.verdict === 'contradicted') return 'danger';
  if (item.verdict === 'not_found') return item.weak_reason ? 'neutral' : 'warning';
  if (item.verdict === 'partly_supported') return 'warning';
  if (item.verdict === 'supported') return 'success';
  return 'neutral';
}

function totalCannotCheck(estimate: CiteSupportEstimate): number {
  return Object.values(estimate.cannot_check ?? {}).reduce((sum, n) => sum + (Number(n) || 0), 0);
}

/**
 * Citation support check panel (docs/dev/WRITING.md part 5): checks whether each cited work's stored
 * local full text (or abstract) supports the citing sentence. Model text is always rendered as plain
 * text (never HTML or Markdown links).
 */
export function PaperCiteSupport({
  ws,
  paper,
  job,
}: {
  ws: WorkspaceId;
  paper: PaperDetail;
  /** The newest `cite_support` job of this paper (independent of writing and review jobs). */
  job?: Job;
}) {
  const { t } = useT();
  const jobText = useJobText();
  const [refresh, setRefresh] = useState(false);
  const [modelText, setModelText] = useState('');
  const { models, invalid } = parseModelOverrides(modelText);
  const view = usePaperCiteSupport(ws, paper.id, refresh);
  const start = useStartPaperCiteSupport(ws, paper.id);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const modelsId = useId();

  const closed = CLOSED.has(paper.status);
  const active = Boolean(job && ACTIVE_JOB_STATES.includes(job.state));
  const report = view.data?.report ?? null;
  const freshSet = new Set(view.data?.fresh ?? []);
  const estimate = view.isError ? null : (view.data?.estimate ?? null);
  const disabled = closed || active || !estimate || start.isPending || Boolean(invalid) || readOnly;

  const run = () => {
    if (disabled) return;
    start.mutate(
      { refresh, ...(models && { models }) },
      {
        onSuccess: (created) =>
          toast.push({ kind: 'success', message: t('web.paper.cite_support.started', { job: created.id }) }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };

  const ordered = report ? [...report.items].sort(compareItems) : [];
  const mainItems = ordered.filter((i) => i.verdict !== 'supported');
  const supportedItems = ordered.filter((i) => i.verdict === 'supported');
  // An item without a key (nothing was sent) cannot be matched to the text: it is not marked.
  const isStale = (i: CiteSupportItem) => Boolean(i.key) && !freshSet.has(i.id);

  return (
    <Section title={t('web.paper.cite_support.title')} id="paper-cite-support">
      <p className="mb-3 text-sm leading-relaxed" data-testid="cite-support-intro">
        {t('web.paper.cite_support.intro')}
      </p>

      {active && job && (
        <div
          className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.progress}`}
          data-testid="cite-support-job"
        >
          <p className="flex flex-wrap items-center gap-2">
            <span>{t('web.paper.cite_support.running', { id: job.id })}</span>
            <JobStateBadge state={job.state} />
            {job.progress?.phase && <span>{jobText.phase(job.progress.phase)}</span>}
            {typeof job.progress?.pairs_total === 'number' && job.progress.pairs_total > 0 && (
              <span className="tabular-nums">
                {t('web.paper.cite_support.running_pairs', {
                  done: job.progress.pairs_done ?? 0,
                  total: job.progress.pairs_total,
                })}
              </span>
            )}
            <Link className="ml-auto" to={`/w/${encodeURIComponent(ws)}/explore/${encodeURIComponent(job.id)}`}>
              {t('web.paper.cite_support.follow_job')}
            </Link>
          </p>
        </div>
      )}

      {estimate && (
        <div className="mb-3 rounded-md border border-stone-200 bg-stone-50 px-3 py-2 text-xs dark:border-stone-700 dark:bg-stone-800/40" data-testid="cite-support-estimate">
          <p className="font-medium">
            {t('web.paper.cite_support.estimate', {
              pairs: estimate.pairs,
              calls: estimate.calls,
              cached: estimate.cached,
              cannot_check: totalCannotCheck(estimate),
            })}
          </p>
          <p className="muted mt-0.5">
            {t('web.paper.cite_support.estimate_basis', {
              fulltext: estimate.by_basis?.fulltext ?? 0,
              abstract: estimate.by_basis?.abstract ?? 0,
            })}
            {estimate.skipped > 0 && ` · ${t('web.paper.cite_support.estimate_skipped', { skipped: estimate.skipped })}`}
          </p>
          <p className="muted mt-0.5">{t('web.paper.cite_support.estimate_note')}</p>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-3 text-sm">
        <button
          type="button"
          className="btn btn-primary"
          disabled={disabled}
          title={readOnly ? hint : undefined}
          onClick={run}
          aria-busy={start.isPending}
        >
          {t('web.paper.cite_support.start')}
        </button>
        <label className="inline-flex items-center gap-2 py-1">
          <input type="checkbox" checked={refresh} onChange={(e) => setRefresh(e.target.checked)} />
          {t('web.paper.cite_support.refresh')}
        </label>
      </div>
      <div className="mb-4">
        <ModelOverridesField id={modelsId} value={modelText} onChange={setModelText} />
      </div>
      {closed && <p className="muted mb-3 text-xs">{t('web.paper.cite_support.closed_hint')}</p>}

      {view.isPending ? (
        <Loading />
      ) : view.isError ? (
        <ErrorState error={view.error} onRetry={() => void view.refetch()} />
      ) : !report ? (
        <EmptyState>{t('web.paper.cite_support.none')}</EmptyState>
      ) : ordered.length === 0 ? (
        <EmptyState>{t('web.paper.cite_support.empty')}</EmptyState>
      ) : (
        <div className="grid gap-3" data-testid="cite-support-results">
          {mainItems.length > 0 && (
            <ul className="grid gap-2" data-testid="cite-support-items">
              {mainItems.map((item) => (
                <li key={item.id}>
                  <SupportItemCard item={item} stale={isStale(item)} />
                </li>
              ))}
            </ul>
          )}
          {supportedItems.length > 0 && (
            <details
              className="rounded-md border border-stone-200 px-3 py-2 text-sm dark:border-stone-700"
              data-testid="cite-support-supported"
            >
              <summary className="cursor-pointer font-medium">
                {t('web.paper.cite_support.supported_summary', { count: supportedItems.length })}
              </summary>
              <ul className="mt-2 grid gap-2">
                {supportedItems.map((item) => (
                  <li key={item.id}>
                    <SupportItemCard item={item} stale={isStale(item)} />
                  </li>
                ))}
              </ul>
            </details>
          )}
        </div>
      )}
    </Section>
  );
}

function SupportItemCard({ item, stale }: { item: CiteSupportItem; stale: boolean }) {
  const { t, label } = useT();
  const sectionLabel = useSectionLabel();
  const weakNote = item.weak_reason ? label(`papers.cite_support.weak.${item.weak_reason}`) : null;
  const fulltextNotFoundNote =
    item.verdict === 'not_found' && !item.weak_reason
      ? t('web.paper.cite_support.not_found_fulltext_note')
      : null;
  const reasonText = item.reason ? label(`papers.cite_support.reason.${item.reason}`) : null;
  const proposedText = item.proposed_verdict ? label(`papers.cite_support.verdict.${item.proposed_verdict}`) : null;

  return (
    <article
      className="rounded-md border border-stone-200 bg-white px-3 py-2 text-sm dark:border-stone-700 dark:bg-stone-900"
      data-testid={`cite-support-item-${item.id}`}
      data-verdict={item.verdict}
      data-weak={item.weak_reason ?? ''}
    >
      <div className="mb-1 flex flex-wrap items-center gap-2 text-xs">
        <span className="font-mono font-semibold">{item.id}</span>
        <span className="font-mono">@{item.citekey}</span>
        <span data-testid={`cite-support-verdict-${item.id}`}>
          <Badge tone={verdictTone(item)}>{label(`papers.cite_support.verdict.${item.verdict}`)}</Badge>
        </span>
        {item.basis && <Badge tone="neutral">{label(`papers.cite_support.basis.${item.basis}`)}</Badge>}
        {item.section && <Badge tone="neutral">{sectionLabel(item.section)}</Badge>}
        <span className="muted font-mono">
          {item.file}:{item.line}
        </span>
        {stale && (
          <span data-testid={`cite-support-stale-${item.id}`}>
            <Badge tone="warning">{t('web.paper.cite_support.stale')}</Badge>
          </span>
        )}
        {item.cached && <span className="muted">{t('web.paper.cite_support.cached')}</span>}
      </div>
      <p className="leading-relaxed">
        <span className="muted text-xs">{t('web.paper.cite_support.sentence')}: </span>
        {item.sentence}
      </p>
      {item.quote && (
        <blockquote className="muted mt-1 border-l-2 border-stone-300 pl-2 text-xs italic dark:border-stone-600">
          {item.quote}
        </blockquote>
      )}
      {item.explanation && (
        <p className="mt-1 text-xs leading-relaxed">
          <span className="font-medium">{t('web.paper.cite_support.explanation')}: </span>
          {item.explanation}
        </p>
      )}
      {weakNote && (
        <p className="muted mt-1 text-xs" data-testid={`cite-support-weak-${item.id}`}>
          {weakNote}
        </p>
      )}
      {fulltextNotFoundNote && (
        <p className="muted mt-1 text-xs" data-testid={`cite-support-not-found-note-${item.id}`}>
          {fulltextNotFoundNote}
        </p>
      )}
      {reasonText && (
        <p className="muted mt-1 text-xs" data-testid={`cite-support-reason-${item.id}`}>
          <span className="font-medium">{t('web.paper.cite_support.reason')}: </span>
          {proposedText
            ? t('web.paper.cite_support.lowered', { reason: reasonText, proposed: proposedText })
            : reasonText}
        </p>
      )}
    </article>
  );
}
