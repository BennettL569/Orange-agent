import { useId, useState } from 'react';
import {
  REVIEWABLE_PAPER_STATUSES,
  type PaperDetail,
  type PaperGate,
  type ReviewItem,
  type ReviewItemResponse,
  type ReviewRoundDetail,
  type ReviewRoundSummary,
  type ReviewSectionResponse,
  type ReviewSeverity,
  type WorkspaceId,
} from '@orange/sdk';
import { useAcceptPaperReview, usePaperReview, usePaperReviews, useStartPaperReview } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { checkItemText, useSectionLabel } from '../lib/paperText';
import { ModelOverridesField, parseModelOverrides } from './ModelOverridesField';
import { useToast } from './Toasts';
import { Badge, EmptyState, ErrorState, Loading, Section, TONE_CLASSES, useErrorText, type Tone } from './ui';

const SEVERITY_TONE: Record<ReviewSeverity, Tone> = { blocker: 'danger', major: 'warning', minor: 'neutral' };
/** Outcome of a section's revision: `rejected` / `too_long` / `failed` / `personal_data` / `edited` / `venue_policy` left the section unchanged. */
const SECTION_TONE: Record<ReviewSectionResponse['status'], Tone> = {
  revised: 'success',
  unchanged: 'neutral',
  failed: 'danger',
  rejected: 'danger',
  too_long: 'warning',
  personal_data: 'warning',
  edited: 'neutral',
  venue_policy: 'warning',
};
const SEVERITIES: ReviewSeverity[] = ['blocker', 'major', 'minor'];

/**
 * The pre-submission self-check (plan §5.12): rounds of AI reviewers (optionally a panel with an area chair), each item with its checked
 * evidence, the revision's answer to it, and the user's acceptance of what is left. Always labelled a
 * self-check: it is never the venue's review.
 */
export function ReviewsPanel({
  ws,
  paper,
  jobActive,
  gates,
}: {
  ws: WorkspaceId;
  paper: PaperDetail;
  jobActive: boolean;
  /** Failing gates of the submittable state (to offer the acceptance of an outdated round). */
  gates: PaperGate[] | undefined;
}) {
  const { t, label } = useT();
  const reviews = usePaperReviews(ws, paper.id);
  const start = useStartPaperReview(ws, paper.id);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [rounds, setRounds] = useState('');
  const [revise, setRevise] = useState(true);
  // null: not touched — the box shows paper.toml and the request says nothing about the panel
  const [panelChoice, setPanelChoice] = useState<boolean | null>(null);
  const panel = panelChoice ?? paper.toml?.review?.panel ?? false;
  const [modelText, setModelText] = useState('');
  const { models, invalid } = parseModelOverrides(modelText);
  const ids = { rounds: useId(), models: useId() };
  // the server decides (409 papers.invalid_transition): only these statuses can be reviewed
  const blocked = !REVIEWABLE_PAPER_STATUSES.includes(paper.status);
  const run = () => {
    if (readOnly) return;
    start.mutate(
      { rounds: rounds ? Number(rounds) : null, revise, ...(panelChoice !== null && { panel: panelChoice }), ...(models && { models }) },
      {
        onSuccess: (job) => toast.push({ kind: 'success', message: t('web.paper.review.started', { job: job.id }) }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };
  return (
    <Section
      title={
        <span className="flex flex-wrap items-center gap-2">
          {t('web.paper.review.title')} <Badge tone="violet">{label('papers.review.kind.pre_submission_self_check')}</Badge>
        </span>
      }
      id="paper-reviews"
    >
      <p className="mb-3 text-sm leading-relaxed" data-testid="self-check-note">
        {t('web.paper.review.intro')}
      </p>
      <div className="flex flex-wrap items-end gap-3 text-sm">
        <div>
          <label className="label" htmlFor={ids.rounds}>
            {t('web.paper.review.rounds')}
          </label>
          <select id={ids.rounds} className="input w-auto" value={rounds} onChange={(e) => setRounds(e.target.value)}>
            <option value="">{t('web.paper.review.rounds_default')}</option>
            {[1, 2, 3].map((n) => (
              <option key={n} value={n}>
                {n}
              </option>
            ))}
          </select>
        </div>
        <label className="inline-flex items-center gap-2 py-1.5">
          <input type="checkbox" checked={revise} onChange={(e) => setRevise(e.target.checked)} />
          {t('web.paper.review.revise')}
        </label>
        <label className="inline-flex items-center gap-2 py-1.5">
          <input type="checkbox" checked={panel} onChange={(e) => setPanelChoice(e.target.checked)} />
          {t('web.paper.review.panel')}
        </label>
        <button type="button" className="btn btn-primary" disabled={blocked || jobActive || start.isPending || Boolean(invalid) || readOnly} title={readOnly ? hint : undefined} onClick={run} aria-busy={start.isPending}>
          {t('web.paper.review.start')}
        </button>
      </div>
      <p className="muted mt-1 text-xs" data-testid="panel-hint">{t('web.paper.review.panel_hint')}</p>
      <div className="mb-4">
        <ModelOverridesField id={ids.models} value={modelText} onChange={setModelText} />
      </div>
      {blocked && (
        <p className="muted mb-3 text-xs">
          {t(paper.status === 'submittable' ? 'web.paper.review.start_hint_submittable' : 'web.paper.review.start_hint')}
        </p>
      )}
      {jobActive && !blocked && <p className="muted mb-3 text-xs">{t('web.paper.review.job_active')}</p>}
      {reviews.isPending ? (
        <Loading />
      ) : reviews.isError ? (
        <ErrorState error={reviews.error} onRetry={() => void reviews.refetch()} />
      ) : (
        <>
          {reviews.data.review_waived && (
            <p className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.neutral}`} data-testid="review-waived">
              {t('web.paper.review.waived', { reason: reviews.data.review_waived.reason ?? '' })}
            </p>
          )}
          {reviews.data.items.length === 0 ? (
            <EmptyState>{t('web.paper.review.none')}</EmptyState>
          ) : (
            <ul className="grid gap-2">
              {reviews.data.items.map((r) => (
                <li key={r.round}>
                  <RoundView
                    ws={ws}
                    pid={paper.id}
                    summary={r}
                    // acceptances and the gates apply to the latest finished round only
                    latest={reviews.data.last_review?.round ?? reviews.data.items[0]?.round ?? r.round}
                    accepted={reviews.data.last_review?.round === r.round ? reviews.data.last_review.accepted : []}
                  />
                </li>
              ))}
            </ul>
          )}
          <AcceptForm
            ws={ws}
            paper={paper}
            hasRounds={reviews.data.items.length > 0}
            waived={Boolean(reviews.data.review_waived)}
            outdated={Boolean(gates?.some((g) => g.gate === 'review_outdated'))}
          />
        </>
      )}
    </Section>
  );
}

function RoundView({
  ws,
  pid,
  summary,
  latest,
  accepted,
}: {
  ws: WorkspaceId;
  pid: string;
  summary: ReviewRoundSummary;
  /** The latest finished round: only its blockers can still be open (older rounds are superseded). */
  latest: number;
  accepted: string[];
}) {
  const { t, label, formatDate } = useT();
  const [open, setOpen] = useState(false);
  const detail = usePaperReview(ws, pid, summary.round, open);
  const superseded = summary.round !== latest;
  const stillOpen = superseded ? [] : summary.open_blockers.filter((x) => !accepted.includes(x));
  return (
    <details
      className="group rounded-md border border-stone-200 px-3 py-2 text-sm open:bg-stone-50 dark:border-stone-700 dark:open:bg-stone-800/40"
      onToggle={(e) => setOpen((e.currentTarget as HTMLDetailsElement).open)}
      data-testid={`round-${summary.round}`}
    >
      <summary className="flex cursor-pointer flex-wrap items-center gap-2">
        <span className="font-medium">{t('web.paper.review.round', { round: summary.round })}</span>
        <Badge tone="violet">{label([`papers.review.kind.${summary.kind}`, 'papers.review.kind.pre_submission_self_check'])}</Badge>
        {summary.created_at && <span className="muted text-xs">{formatDate(summary.created_at)}</span>}
        <Badge tone={summary.blockers > 0 ? 'danger' : 'neutral'}>{t('web.paper.review.blockers', { count: summary.blockers })}</Badge>
        <Badge tone={summary.majors > 0 ? 'warning' : 'neutral'}>{t('web.paper.review.majors', { count: summary.majors })}</Badge>
        <Badge>{t('web.paper.review.minors', { count: summary.minors })}</Badge>
        {summary.hidden_pieces > 0 && <Badge tone="danger">{t('web.paper.review.hidden', { count: summary.hidden_pieces })}</Badge>}
        {superseded ? (
          summary.open_blockers.length > 0 && (
            <span className="muted text-xs" data-testid={`round-${summary.round}-superseded`}>
              {t('web.paper.review.superseded', { round: latest })}
            </span>
          )
        ) : stillOpen.length > 0 ? (
          <span className="text-xs text-red-700 dark:text-red-300">{t('web.paper.review.open_blockers', { ids: stillOpen.join(', ') })}</span>
        ) : summary.open_blockers.length > 0 ? (
          <span className="muted text-xs">{t('web.paper.review.all_accepted')}</span>
        ) : null}
      </summary>
      {open &&
        (detail.isPending ? (
          <Loading />
        ) : detail.isError ? (
          <ErrorState error={detail.error} onRetry={() => void detail.refetch()} />
        ) : (
          <RoundDetail round={detail.data} />
        ))}
    </details>
  );
}

function RoundDetail({ round }: { round: ReviewRoundDetail }) {
  const { t, label } = useT();
  const sectionLabel = useSectionLabel();
  const responses = new Map<string, ReviewItemResponse>();
  for (const section of round.response?.sections ?? []) for (const r of section.responses ?? []) responses.set(r.item_id, r);
  const reviewers = Object.entries(round.reviewers ?? {});
  const revised = round.response?.sections ?? [];
  const unassigned = round.response?.unassigned ?? [];
  const setAside = round.set_aside ?? [];
  return (
    <div className="mt-3 grid gap-3">
      {reviewers.length > 0 && (
        <ul className="muted grid gap-1 text-xs" aria-label={t('web.paper.review.reviewers')}>
          {reviewers.map(([role, r]) => (
            <li key={role}>
              {reviewerName(t, role)}
              {': '}
              {r.status === 'failed' ? (
                <span className="text-red-700 dark:text-red-300">{t('web.paper.review.reviewer_failed')}</span>
              ) : r.status === 'skipped' ? (
                t('web.paper.review.reviewer_skipped')
              ) : (
                t('web.paper.review.reviewer_ok')
              )}
              {r.model && <span className="font-mono"> · {r.model}</span>}
            </li>
          ))}
        </ul>
      )}
      {Boolean(round.panel) && round.reviewers?.area_chair?.summary && (
        <div data-testid="round-assessment">
          <h4 className="label">{t('web.paper.review.assessment')}</h4>
          <p className="text-sm leading-relaxed">{round.reviewers.area_chair.summary}</p>
        </div>
      )}
      {SEVERITIES.map((sev) => {
        const items = round.items.filter((i) => i.severity === sev);
        if (items.length === 0) return null;
        return (
          <div key={sev}>
            <h4 className="label">{label(`papers.review.md.severity.${sev}`)}</h4>
            <ul className="grid gap-2">
              {items.map((item) => (
                <li key={item.id}>
                  <ItemView item={item} accepted={round.accepted.includes(item.id)} response={responses.get(item.id)} />
                </li>
              ))}
            </ul>
          </div>
        );
      })}
      {round.items.length === 0 && <p className="muted text-sm">{t('web.paper.review.no_items')}</p>}
      {setAside.length > 0 && (
        <details
          className="rounded-md border border-stone-200 px-3 py-2 text-sm dark:border-stone-700"
          data-testid="round-set-aside"
        >
          <summary className="cursor-pointer font-medium">{t('web.paper.review.set_aside', { count: setAside.length })}</summary>
          <ul className="mt-2 grid gap-2">
            {setAside.map((item) => (
              <li key={item.id}>
                <ItemView item={item} accepted={false} />
              </li>
            ))}
          </ul>
        </details>
      )}
      {round.checklist.length > 0 && (
        <div>
          <h4 className="label">{t('web.paper.review.checklist')}</h4>
          <ul className="grid gap-1 text-xs">
            {round.checklist.map((c) => (
              <li key={c.item}>
                {label([`points.rigor.${c.item}`])}: <strong>{label(`papers.review.md.verdict.${c.verdict}`)}</strong>
                {new Set(Object.values(c.by ?? {})).size > 1 && (
                  <span>
                    {' ('}
                    {Object.entries(c.by ?? {})
                      .map(([n, verdict]) => `${reviewerName(t, `methods_${n}`)}: ${label(`papers.review.md.verdict.${verdict}`)}`)
                      .join(t('web.paper.review.list_sep'))}
                    {')'}
                  </span>
                )}
                {c.note && <span className="muted"> — {c.note}</span>}
              </li>
            ))}
          </ul>
        </div>
      )}
      {(revised.length > 0 || unassigned.length > 0) && (
        <div data-testid="round-revision">
          <h4 className="label">{t('web.paper.review.revision')}</h4>
          <ul className="grid gap-2 text-xs">
            {revised.map((sec) => (
              <li key={sec.section} data-testid={`revision-${sec.section}`}>
                <span className="font-medium">{sec.heading || sectionLabel(sec.section)}</span>{' '}
                <Badge tone={SECTION_TONE[sec.status] ?? 'neutral'}>{label(`papers.review.md.section_status.${sec.status}`)}</Badge>
                {(sec.notes ?? []).length > 0 && (
                  <div className="mt-1">
                    <span className="muted">{label('papers.review.md.notes')}</span>
                    <ul className="ml-4 list-disc">
                      {(sec.notes ?? []).map((note, i) => (
                        <li key={i}>{note}</li>
                      ))}
                    </ul>
                  </div>
                )}
              </li>
            ))}
          </ul>
          {unassigned.length > 0 && (
            <p className="mt-2 text-xs" data-testid="revision-unassigned">
              {label('papers.review.md.unassigned', { items: unassigned.join(', ') })}
            </p>
          )}
        </div>
      )}
      {round.dropped.length > 0 && <p className="muted text-xs">{t('web.paper.review.dropped', { count: round.dropped.length })}</p>}
      <p className="muted text-xs">{t('web.paper.review.files', { dir: round.dir })}</p>
    </div>
  );
}

/** The name of a key of a round's `reviewers` (`methods`, `citations`, `methods_<n>`, `area_chair`). */
function reviewerName(t: ReturnType<typeof useT>['t'], role: string): string {
  const member = /^methods_(\d+)$/.exec(role);
  if (member) return t('web.paper.review.reviewer_panel', { number: Number(member[1]) });
  if (role === 'methods') return t('web.paper.review.reviewer_methods');
  if (role === 'citations') return t('web.paper.review.reviewer_citations');
  if (role === 'area_chair') return t('web.paper.review.reviewer_chair');
  return t('web.paper.review.reviewer_other', { role });
}

/** What the review panel adds to an item: who raised it, how its severity came about, the other
 * reviewers' wording and what the area chair said. All model text is rendered as text. */
function PanelNotes({ item }: { item: ReviewItem }) {
  const { t, label } = useT();
  const raised = item.raised ?? [];
  if (raised.length === 0 && !item.carried_from && item.ac !== 'disputed') return null;
  const severity = (value: ReviewSeverity) => label(`papers.review.md.severity.${value}`);
  const who = (number: number) => reviewerName(t, `methods_${number}`);
  const others = raised.slice(1);
  return (
    <div className="mt-1 grid gap-1 text-xs" data-testid={`panel-notes-${item.id}`}>
      {raised.length > 0 && (
        <p className="muted">
          {t('web.paper.review.raised_by', {
            list: raised.map((r) => t('web.paper.review.raised_one', { reviewer: who(r.reviewer), severity: severity(r.severity) })).join(t('web.paper.review.list_sep')),
          })}
        </p>
      )}
      {new Set(raised.map((r) => r.severity)).size > 1 && (
        <p className="muted">{t('web.paper.review.severity_explained', { severity: severity(item.severity) })}</p>
      )}
      {others.length > 0 && (
        <details>
          <summary className="cursor-pointer">{t('web.paper.review.other_wording', { count: others.length })}</summary>
          <ul className="ml-4 list-disc">
            {others.map((r) => (
              <li key={r.id}>
                <span className="font-medium">{who(r.reviewer)}</span>: {r.issue}{' '}
                <span className="muted">
                  {t('web.paper.review.change')} {r.required_change}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
      {item.agreement && <p>{t('web.paper.review.agreement', { text: item.agreement })}</p>}
      {item.carried_from && <p>{t('web.paper.review.carried', { round: item.carried_from })}</p>}
      {item.ac === 'disputed' && <p className={`rounded border px-2 py-1 ${TONE_CLASSES.warning}`}>{t('web.paper.review.disputed_reason', { reason: item.ac_reason ?? '' })}</p>}
      {item.ac === 'overruled' && item.ac_rule && <p className="muted">{t(`web.paper.review.overruled_${item.ac_rule}`, { reason: item.ac_reason ?? '' })}</p>}
      {item.ac === 'not_covered' && <p className="muted">{t('web.paper.review.not_covered')}</p>}
      {item.ac === 'set_aside' && <p>{t('web.paper.review.set_aside_reason', { reason: item.ac_reason ?? '' })}</p>}
    </div>
  );
}

export function ItemView({ item, accepted, response }: { item: ReviewItem; accepted: boolean; response?: ReviewItemResponse }) {
  const tr = useT();
  const { t, label } = tr;
  const sectionLabel = useSectionLabel();
  const own = item.origin === 'check' ? checkItemText(tr, item) : null;
  return (
    <article className="rounded-md border border-stone-200 bg-white px-3 py-2 text-sm dark:border-stone-700 dark:bg-stone-900" data-testid={`item-${item.id}`}>
      <div className="mb-1 flex flex-wrap items-center gap-2 text-xs">
        <span className="font-mono font-semibold">{item.id}</span>
        <Badge tone={SEVERITY_TONE[item.severity]}>{label(`papers.review.md.severity.${item.severity}`)}</Badge>
        <span className="muted">{label(`papers.review.md.origin.${item.origin}`)}</span>
        {item.section && <Badge>{sectionLabel(item.section)}</Badge>}
        {item.ac === 'disputed' && <Badge tone="warning">{t('web.paper.review.disputed')}</Badge>}
        {accepted && <Badge tone="neutral">{t('web.paper.review.accepted')}</Badge>}
      </div>
      <p className="leading-relaxed">{own ? own.issue : item.issue}</p>
      {item.quote && (
        <blockquote className="muted mt-1 border-l-2 border-stone-300 pl-2 text-xs italic dark:border-stone-600">
          “{item.quote}” {!item.quote_found && <span className="not-italic text-amber-700 dark:text-amber-300">({t('web.paper.review.quote_not_found')})</span>}
        </blockquote>
      )}
      {item.downgraded && item.proposed_severity && (
        <p className="muted mt-1 text-xs">
          {tr.tryT(`papers.review.md.downgraded.${item.downgraded}`, { proposed: label(`papers.review.md.severity.${item.proposed_severity}`) }) ??
            t('web.paper.review.downgraded', { proposed: label(`papers.review.md.severity.${item.proposed_severity}`) })}
        </p>
      )}
      <p className="mt-1 text-xs">
        <span className="font-medium">{t('web.paper.review.change')}</span> {own ? own.fix : item.required_change}
      </p>
      {item.evidence.length > 0 && (
        <p className="muted mt-1 text-xs">
          {t('web.paper.review.evidence')} <span className="font-mono">{item.evidence.join(' · ')}</span>
        </p>
      )}
      <PanelNotes item={item} />
      {response && (
        <p className={`mt-1 rounded px-2 py-1 text-xs ${response.action === 'changed' ? TONE_CLASSES.success : TONE_CLASSES.neutral} border`}>
          {label(`papers.review.md.action.${response.action}`)}
          {response.change ? `: ${response.change}` : response.reason ? `: ${response.reason}` : ''}
        </p>
      )}
    </article>
  );
}

/**
 * Accept the open blockers of the latest round, or — when none is open and the paper changed since —
 * that round for the current text, or (before any round) waive the self-check. Two separate steps: the
 * blockers are sent as `items`, so accepting them never also counts an older round as a self-check of
 * the current text. A reason is always required and stays with the paper.
 */
function AcceptForm({
  ws,
  paper,
  hasRounds,
  waived,
  outdated,
}: {
  ws: WorkspaceId;
  paper: PaperDetail;
  hasRounds: boolean;
  waived: boolean;
  outdated: boolean;
}) {
  const { t } = useT();
  const accept = useAcceptPaperReview(ws, paper.id);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [reason, setReason] = useState('');
  const [unchecked, setUnchecked] = useState<Set<string>>(new Set());
  const id = useId();
  const last = paper.last_review;
  const open = last ? last.open_blockers.filter((x) => !last.accepted.includes(x)) : [];
  // the latest round's items give each blocker's issue text (first ~160 characters)
  const round = usePaperReview(ws, paper.id, last?.round ?? 0, open.length > 0);
  const issueOf = (itemId: string): string => {
    const item = round.data?.items.find((i) => i.id === itemId);
    const text = item?.issue ?? '';
    return text.length > 160 ? `${text.slice(0, 160)}…` : text;
  };
  if (waived && !hasRounds) return null;
  if (paper.status === 'submittable' || paper.status === 'archived' || paper.status === 'cancelled') return null;
  if (hasRounds && open.length === 0 && !outdated) return null; // nothing to accept
  const mode = hasRounds ? 'accept' : 'waive';
  const chosen = open.filter((x) => !unchecked.has(x));
  const toggle = (itemId: string, on: boolean) =>
    setUnchecked((prev) => {
      const next = new Set(prev);
      if (on) next.delete(itemId);
      else next.add(itemId);
      return next;
    });
  const canSubmit = !readOnly && reason.trim() && (open.length === 0 || chosen.length > 0);
  return (
    <form
      className="mt-4 rounded-md border border-dashed border-stone-300 p-3 dark:border-stone-700"
      onSubmit={(e) => {
        e.preventDefault();
        if (!canSubmit) return;
        accept.mutate(
          // with items the server accepts exactly these blockers (not the round for the current text)
          open.length > 0 ? { reason: reason.trim(), items: chosen } : { reason: reason.trim() },
          {
            onSuccess: () => {
              setReason('');
              setUnchecked(new Set());
              toast.push({ kind: 'success', message: t(mode === 'accept' ? 'web.paper.review.accept_done' : 'web.paper.review.waive_done') });
            },
            onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
          },
        );
      }}
      data-testid={`review-${mode}`}
    >
      <p className="mb-2 text-xs leading-relaxed">
        {mode === 'accept'
          ? open.length > 0
            ? t('web.paper.review.accept_items_intro', { count: open.length })
            : t('web.paper.review.accept_outdated_intro')
          : t('web.paper.review.waive_intro')}
        {mode === 'accept' && open.length > 0 && outdated && ` ${t('web.paper.review.accept_then_outdated')}`}
      </p>
      {mode === 'accept' && open.length > 0 && (
        <ul className="mb-3 grid gap-1.5" aria-label={t('web.paper.review.accept_list')}>
          {open.map((itemId) => (
            <li key={itemId}>
              <label className="inline-flex items-start gap-2 text-sm">
                <input
                  type="checkbox"
                  className="mt-1"
                  checked={!unchecked.has(itemId)}
                  onChange={(e) => toggle(itemId, e.target.checked)}
                />
                <span>
                  <span className="font-mono text-xs font-semibold">{itemId}</span>{' '}
                  {last?.disputed?.includes(itemId) && <Badge tone="warning">{t('web.paper.review.disputed')}</Badge>}
                  {issueOf(itemId) && <span className="muted block text-xs">{issueOf(itemId)}</span>}
                </span>
              </label>
            </li>
          ))}
        </ul>
      )}
      {mode === 'accept' && open.length > 0 && chosen.length === 0 && (
        <p className="mb-2 text-xs text-amber-700 dark:text-amber-300">{t('web.paper.review.pick_one')}</p>
      )}
      <label className="label" htmlFor={id}>
        {t('web.paper.review.reason')}
      </label>
      <textarea id={id} className="input min-h-16" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={2000} required />
      <button type="submit" className="btn btn-sm mt-2" disabled={!canSubmit || accept.isPending} title={readOnly ? hint : undefined}>
        {mode === 'accept' ? (open.length > 0 ? t('web.paper.review.accept') : t('web.paper.review.accept_round')) : t('web.paper.review.waive')}
      </button>
    </form>
  );
}
