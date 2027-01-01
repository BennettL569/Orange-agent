import { useCallback, useEffect, useId, useMemo, useRef, useState, type ChangeEvent, type FormEvent } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router';
import { POINT_STATUSES, type ExploreDepth, type PackResult, type PointOrigin, type PointRow, type PointStatus, type WorkspaceId } from '@orange/sdk';
import { useAddPoint, useBatchArchive, useBatchVerify, useConfig, useConfirmPoints, useExportPack, usePoints, useVenues, type ArchiveChoice } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { ArchiveDialog, ArchivePointDialog } from '../components/ArchiveDialog';
import { RescoreDialog } from '../components/RescoreDialog';
import {
  ConclusionBadge,
  EvidenceBadge,
  FlagBadges,
  LegacyBadge,
  LevelBadge,
  NeedsReviewBadge,
  OriginBadge,
  StageBadge,
  StatusBadge,
  changedUnchecked,
  packVerified,
} from '../components/domain';
import { NewPaperDialog } from '../components/NewPaperDialog';
import { PointActions } from '../components/PointActions';
import { ImportPointsDialog } from '../components/PointDrafts';
import { useToast } from '../components/Toasts';
import { Dialog, EmptyState, ErrorState, Field, Loading, PageHeader, TONE_CLASSES, useErrorText } from '../components/ui';
import { useVenueName } from '../components/venueNames';
import { PACK_MAX_POINTS, PackResultView } from '../components/WritingPack';
import { useT } from '../i18n/useT';
import { MAX_POINT_PDFS, pointPdfProblem } from '../lib/files';
import { batchVerifiable, BOARD_COLUMNS, confirmableDraft, failedCheck, filterPoints, needsRescore, sortPoints, type PointFilter, type SortKey } from '../lib/points';
import { showsOrangesView, useMarkScoresSeen } from '../lib/scoresSeen';
import { useMoney } from '../lib/useMoney';
import { usePageTitle } from '../lib/usePageTitle';

const SORT_KEYS: SortKey[] = ['composite', 'updated', 'id', 'cost', 'title'];

function readFilter(params: URLSearchParams): PointFilter & { sort: SortKey; view: 'board' | 'list' } {
  const status = params.get('status');
  const origin = params.get('origin');
  const sort = params.get('sort') as SortKey | null;
  return {
    q: params.get('q') ?? '',
    origin: origin === 'agent' || origin === 'user' ? origin : 'all',
    status: status && (POINT_STATUSES as readonly string[]).includes(status) ? (status as PointStatus) : 'all',
    needsInput: params.get('needs') === '1',
    showArchived: params.get('archived') === '1' || status === 'archived',
    sort: sort && SORT_KEYS.includes(sort) ? sort : 'composite',
    view: params.get('view') === 'list' ? 'list' : 'board',
  };
}

/** Research point board: kanban by status + list view (plan §5.3.1), with filters, sort and actions. */
export function BoardPage() {
  const { ws = '' } = useParams();
  const { t, label } = useT();
  const [params, setParams] = useSearchParams();
  const f = readFilter(params);
  const points = usePoints(ws, f.showArchived);
  const { readOnly, hint } = useReadOnly(ws);
  const [adding, setAdding] = useState(false);
  const [importing, setImporting] = useState(false);
  // here and not in the card: a card moves to another column, or disappears, when its status changes
  const [archiving, setArchiving] = useState<PointRow | null>(null);
  usePageTitle(t('web.points.title'), ws);

  const set = (key: string, value: string | null) => {
    const next = new URLSearchParams(params);
    if (value === null || value === '' || value === 'all') next.delete(key);
    else next.set(key, value);
    setParams(next, { replace: true });
  };

  const visible = useMemo(() => sortPoints(filterPoints(points.data ?? [], f), f.sort), [points.data, f.q, f.origin, f.status, f.needsInput, f.showArchived, f.sort]); // eslint-disable-line react-hooks/exhaustive-deps

  return (
    <>
      <PageHeader
        title={t('web.points.title')}
        subtitle={points.data ? t('web.points.count', { shown: visible.length, total: points.data.length }) : undefined}
        actions={
          <>
          <Link to={`/w/${encodeURIComponent(ws)}/points/rate`} className="mr-1 text-sm">
            {t('web.rate.mine')}
          </Link>
          <button type="button" className="btn btn-primary" onClick={() => setAdding(true)} disabled={readOnly} title={readOnly ? hint : undefined}>
            {t('web.points.add.button')}
          </button>
          <button type="button" className="btn" onClick={() => setImporting(true)} disabled={readOnly} title={readOnly ? hint : undefined}>
            {t('web.points.import.button')}
          </button>
          <div className="inline-flex rounded-md border border-stone-300 bg-white p-0.5 dark:border-stone-700 dark:bg-stone-950" role="group" aria-label={t('web.points.view')}>
            {(['board', 'list'] as const).map((v) => (
              <button
                key={v}
                type="button"
                aria-pressed={f.view === v}
                className={`rounded px-3 py-1 text-sm transition-colors ${f.view === v ? 'bg-stone-800 font-medium text-white dark:bg-stone-200 dark:text-stone-900' : 'hover:bg-stone-100 dark:hover:bg-stone-800'}`}
                onClick={() => set('view', v === 'board' ? null : v)}
              >
                {t(`web.points.view_${v}`)}
              </button>
            ))}
          </div>
          </>
        }
      />

      <form className="card mb-5 grid grid-cols-2 items-end gap-3 p-3 md:grid-cols-6" role="search" onSubmit={(e) => e.preventDefault()}>
        <div className="col-span-2">
          <label className="label" htmlFor="pf-q">
            {t('web.points.filter.search')}
          </label>
          <input id="pf-q" type="search" className="input" value={f.q} onChange={(e) => set('q', e.target.value)} placeholder={t('web.points.filter.search_placeholder')} />
        </div>
        <div>
          <label className="label" htmlFor="pf-origin">
            {t('web.points.filter.origin')}
          </label>
          <select id="pf-origin" className="input" value={f.origin} onChange={(e) => set('origin', e.target.value)}>
            <option value="all">{t('web.common.all')}</option>
            {(['agent', 'user'] as PointOrigin[]).map((o) => (
              <option key={o} value={o}>
                {label(`points.origin.${o}`)}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="pf-status">
            {t('web.points.filter.status')}
          </label>
          <select id="pf-status" className="input" value={f.status} onChange={(e) => set('status', e.target.value)}>
            <option value="all">{t('web.common.all')}</option>
            {POINT_STATUSES.map((s) => (
              <option key={s} value={s}>
                {label(`points.status.${s}`)}
              </option>
            ))}
          </select>
        </div>
        <div>
          <label className="label" htmlFor="pf-sort">
            {t('web.points.filter.sort')}
          </label>
          <select id="pf-sort" className="input" value={f.sort} onChange={(e) => set('sort', e.target.value === 'composite' ? null : e.target.value)}>
            {SORT_KEYS.map((k) => (
              <option key={k} value={k}>
                {t(`web.points.sort.${k}`)}
              </option>
            ))}
          </select>
        </div>
        <div className="flex flex-col gap-1 text-sm">
          <label className="inline-flex items-center gap-2">
            <input type="checkbox" checked={f.needsInput} onChange={(e) => set('needs', e.target.checked ? '1' : null)} />
            {t('web.points.filter.needs_input')}
          </label>
          <label className="inline-flex items-center gap-2">
            <input type="checkbox" checked={f.showArchived} onChange={(e) => set('archived', e.target.checked ? '1' : null)} />
            {t('web.points.filter.show_archived')}
          </label>
        </div>
      </form>

      {points.data && <LegacyScoresNotice ws={ws} points={points.data} />}
      {points.isPending ? (
        <Loading />
      ) : points.isError ? (
        <ErrorState error={points.error} onRetry={() => void points.refetch()} />
      ) : points.data.length === 0 ? (
        <EmptyState>{t('web.points.empty')}</EmptyState>
      ) : f.view === 'list' ? (
        <PointTable ws={ws} points={visible} onArchive={setArchiving} />
      ) : (
        <Kanban ws={ws} points={visible} showArchived={f.showArchived} onlyStatus={f.status} onArchive={setArchiving} />
      )}
      {archiving && <ArchivePointDialog ws={ws} point={archiving} onClose={() => setArchiving(null)} />}
      {adding && <AddPointDialog ws={ws} onClose={() => setAdding(false)} />}
      {importing && <ImportPointsDialog ws={ws} onClose={() => setImporting(false)} />}
    </>
  );
}

/** The ids of the cards or rows that tell what Orange thinks: a later rating of them is not blind. */
const withOrangesView = (points: PointRow[]) => points.filter((p) => showsOrangesView(p.composite, p.conclusion)).map((p) => p.id);

/**
 * Scores of an older rubric are shown but never ranked (plan §5.20): offer to re-score those points,
 * with the estimate first (`POST …/points:rescore {dry_run}`).
 */
function LegacyScoresNotice({ ws, points }: { ws: WorkspaceId; points: PointRow[] }) {
  const { t } = useT();
  const [open, setOpen] = useState(false);
  const legacy = points.filter(needsRescore);
  if (legacy.length === 0) return null;
  return (
    <div role="status" className={`mb-4 flex flex-wrap items-center gap-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="legacy-notice">
      <span>{t('web.points.legacy_notice', { count: legacy.length })}</span>
      <button type="button" className="btn btn-sm" onClick={() => setOpen(true)}>
        {t('web.points.rescore.button')}
      </button>
      {open && <RescoreDialog ws={ws} ids={legacy.map((p) => p.id)} onClose={() => setOpen(false)} />}
    </div>
  );
}

function Kanban({
  ws,
  points,
  showArchived,
  onlyStatus,
  onArchive,
}: {
  ws: string;
  points: PointRow[];
  showArchived: boolean;
  onlyStatus: PointStatus | 'all';
  onArchive: (point: PointRow) => void;
}) {
  const { t, label } = useT();
  const columns = BOARD_COLUMNS.filter((s) => (onlyStatus === 'all' ? showArchived || s !== 'archived' : s === onlyStatus));
  const byStatus = new Map<PointStatus, PointRow[]>();
  for (const p of points) byStatus.set(p.status, [...(byStatus.get(p.status) ?? []), p]);
  useMarkScoresSeen(ws, withOrangesView(points));
  const scrollerRef = useRef<HTMLDivElement>(null);
  const [scrollCue, setScrollCue] = useState({ left: false, right: false, ratio: 1, offset: 0 });

  const updateScroll = useCallback(() => {
    const el = scrollerRef.current;
    if (!el) return;
    const { scrollLeft, clientWidth, scrollWidth } = el;
    const left = scrollLeft > 4;
    const right = scrollLeft + clientWidth < scrollWidth - 4;
    const ratio = scrollWidth > 0 ? Math.min(1, clientWidth / scrollWidth) : 1;
    const offset = scrollWidth > 0 ? scrollLeft / scrollWidth : 0;
    setScrollCue((prev) =>
      prev.left === left && prev.right === right && Math.abs(prev.ratio - ratio) < 0.005 && Math.abs(prev.offset - offset) < 0.005
        ? prev
        : { left, right, ratio, offset },
    );
  }, []);

  useEffect(() => {
    updateScroll();
    const el = scrollerRef.current;
    if (!el) return;
    const ro = typeof ResizeObserver !== 'undefined' ? new ResizeObserver(updateScroll) : null;
    ro?.observe(el);
    window.addEventListener('resize', updateScroll);
    return () => {
      ro?.disconnect();
      window.removeEventListener('resize', updateScroll);
    };
  }, [updateScroll, columns.length, points.length]);

  return (
    <div className="relative -mx-4 [contain:paint]">
      <div
        ref={scrollerRef}
        onScroll={updateScroll}
        className="orange-scrollbar overflow-x-auto px-4 pb-3"
        tabIndex={0}
        role="region"
        aria-label={t('web.points.board_label')}
      >
        <div className="flex gap-3">
          {columns.map((status) => {
            const items = byStatus.get(status) ?? [];
            return (
              <section
                key={status}
                aria-labelledby={`col-${status}`}
                className="flex w-72 shrink-0 flex-col rounded-lg border border-stone-200/80 bg-stone-100/75 p-2 dark:border-stone-800 dark:bg-stone-900/55"
                data-testid={`column-${status}`}
              >
                <h2 id={`col-${status}`} className="mb-2 flex items-center justify-between px-1 font-sans text-sm font-semibold">
                  <span>{label(`points.status.${status}`)}</span>
                  <span className="muted tabular-nums">{items.length}</span>
                </h2>
                <ul className="flex flex-col gap-2">
                  {items.length === 0 && <li className="muted px-1 py-3 text-center text-xs">{t('web.points.column_empty')}</li>}
                  {items.map((p) => (
                    <li key={p.id}>
                      <PointCard ws={ws} point={p} onArchive={onArchive} />
                    </li>
                  ))}
                </ul>
              </section>
            );
          })}
        </div>
      </div>
      {scrollCue.left && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute top-0 bottom-5 left-0 flex w-12 items-start bg-gradient-to-r from-paper via-paper/85 to-transparent pt-2.5 pl-2 dark:from-stone-950 dark:via-stone-950/85"
        >
          <span className="inline-flex h-6 w-6 items-center justify-center rounded-full border border-stone-300/90 bg-white/95 text-sm leading-none font-semibold text-stone-700 shadow-sm dark:border-stone-700 dark:bg-stone-900/95 dark:text-stone-200">
            ‹
          </span>
        </div>
      )}
      {scrollCue.right && (
        <div
          aria-hidden="true"
          className="pointer-events-none absolute top-0 right-0 bottom-5 flex w-16 items-start justify-end bg-gradient-to-l from-paper via-paper/85 to-transparent pt-2.5 pr-2 dark:from-stone-950 dark:via-stone-950/85"
        >
          <span className="inline-flex h-6 w-6 items-center justify-center rounded-full border border-stone-300/90 bg-white/95 text-sm leading-none font-semibold text-stone-700 shadow-sm dark:border-stone-700 dark:bg-stone-900/95 dark:text-stone-200">
            ›
          </span>
        </div>
      )}
      {scrollCue.ratio < 0.99 && (
        <div aria-hidden="true" className="mx-4 mt-1 h-1.5 overflow-hidden rounded-full bg-stone-200/90 dark:bg-stone-800">
          <div
            className="h-full rounded-full bg-stone-400/90 dark:bg-stone-500"
            style={{ width: `${Math.max(8, scrollCue.ratio * 100)}%`, marginLeft: `${scrollCue.offset * 100}%` }}
          />
        </div>
      )}
    </div>
  );
}

function Pinned() {
  const { t } = useT();
  return (
    <>
      <span aria-hidden="true">📌</span>
      <span className="sr-only">{t('web.points.pinned')}</span>
    </>
  );
}

function PointCard({ ws, point, onArchive }: { ws: string; point: PointRow; onArchive: (point: PointRow) => void }) {
  const { t, formatScore } = useT();
  const venueName = useVenueName(ws);
  const money = useMoney(ws);
  const top = point.best;
  return (
    <article className="card p-3" aria-labelledby={`card-${point.id}`} data-testid={`card-${point.id}`}>
      <div className="mb-1 flex items-center gap-1.5 text-xs">
        <span className="muted font-mono">{point.id}</span>
        {point.pinned && <Pinned />}
        <span className="ml-auto inline-flex items-baseline gap-1" data-testid={`composite-${point.id}`}>
          <span className="muted">{t('web.points.composite_short')}</span>
          <span className="font-serif text-sm font-semibold tabular-nums">{formatScore(point.composite)}</span>
        </span>
      </div>
      <h3 id={`card-${point.id}`} className="mb-2 font-sans text-sm leading-snug font-semibold">
        <Link to={`/w/${encodeURIComponent(ws)}/points/${encodeURIComponent(point.id)}`}>{point.title}</Link>
      </h3>
      <div className="mb-2 flex flex-wrap gap-1">
        <OriginBadge origin={point.origin} />
        {point.status === 'in_progress' && <StageBadge stage={point.stage} />}
        <EvidenceBadge point={point} />
        {point.conclusion && <ConclusionBadge value={point.conclusion} />}
        <FlagBadges flags={point.flags} ws={ws} pointId={point.id} />
        {point.needs_human_review && <NeedsReviewBadge />}
        {point.legacy_scores && <LegacyBadge />}
      </div>
      <p className="muted mb-2 flex flex-wrap gap-x-3 text-xs">
        {top && (
          <span>
            {t('web.points.top_target')}: {venueName(top.target_id)}
          </span>
        )}
        <span>{money.cost(point.cost_usd)}</span>
      </p>
      <PointActions ws={ws} point={point} onArchive={() => onArchive(point)} />
    </article>
  );
}


function PointTable({ ws, points, onArchive }: { ws: string; points: PointRow[]; onArchive: (point: PointRow) => void }) {
  const { t, formatScore } = useT();
  const venueName = useVenueName(ws);
  const money = useMoney(ws);
  const [selected, setSelected] = useState<ReadonlySet<string>>(() => new Set());
  useMarkScoresSeen(ws, withOrangesView(points));
  if (points.length === 0) return <EmptyState>{t('web.points.no_match')}</EmptyState>;
  // only points that are shown count: a filter change never exports a hidden point
  const chosen = points.filter((p) => selected.has(p.id));
  const allChosen = chosen.length === points.length;
  const toggle = (id: string, on: boolean) =>
    setSelected((prev) => {
      const next = new Set(prev);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  const toggleAll = (on: boolean) => setSelected(on ? new Set(points.map((p) => p.id)) : new Set());
  return (
    <>
      <PackSelectionBar ws={ws} points={chosen} onClear={() => setSelected(new Set())} />
      <div className="card orange-scrollbar overflow-x-auto">
        <table className="data-table min-w-[960px]">
          <caption className="sr-only">{t('web.points.title')}</caption>
          <thead>
            <tr>
              <th scope="col" className="w-8">
                <input
                  type="checkbox"
                  aria-label={t('web.points.pick.all')}
                  checked={allChosen}
                  ref={(el) => {
                    if (el) el.indeterminate = chosen.length > 0 && !allChosen;
                  }}
                  onChange={(e) => toggleAll(e.target.checked)}
                />
              </th>
              <th scope="col">{t('web.points.col.id')}</th>
              <th scope="col">{t('web.points.col.title')}</th>
              <th scope="col">{t('web.points.col.origin')}</th>
              <th scope="col">{t('web.points.col.status')}</th>
              <th scope="col">{t('web.points.col.conclusion')}</th>
              <th scope="col" className="text-right">
                {t('web.points.col.composite')}
              </th>
              <th scope="col">{t('web.points.col.top_target')}</th>
              <th scope="col" className="text-right">
                {t('web.points.col.cost')}
              </th>
              <th scope="col">{t('web.points.col.actions')}</th>
            </tr>
          </thead>
          <tbody>
            {points.map((p) => {
              const top = p.best;
              return (
                <tr key={p.id} data-testid={`row-${p.id}`}>
                  <td>
                    <input
                      type="checkbox"
                      aria-label={t('web.points.pick.row', { id: p.id })}
                      checked={selected.has(p.id)}
                      onChange={(e) => toggle(p.id, e.target.checked)}
                    />
                  </td>
                  <td className="font-mono text-xs whitespace-nowrap">
                    {p.pinned && (
                      <>
                        <Pinned />{' '}
                      </>
                    )}
                    {p.id}
                  </td>
                  <td className="max-w-sm">
                    <Link to={`/w/${encodeURIComponent(ws)}/points/${encodeURIComponent(p.id)}`} className="font-medium">
                      {p.title}
                    </Link>
                    <div className="mt-1 flex flex-wrap gap-1">
                      <EvidenceBadge point={p} />
                      <FlagBadges flags={p.flags} ws={ws} pointId={p.id} />
                      {p.needs_human_review && <NeedsReviewBadge />}
                    </div>
                  </td>
                  <td>
                    <OriginBadge origin={p.origin} />
                  </td>
                  <td>
                    <span className="inline-flex flex-wrap items-center gap-1">
                      <StatusBadge status={p.status} checked={p.evidence_type === 'reasoning' && p.open_fixes != null} revised={changedUnchecked(p)} />
                      {p.status === 'in_progress' && <StageBadge stage={p.stage} />}
                    </span>
                  </td>
                  <td>{p.conclusion ? <ConclusionBadge value={p.conclusion} /> : <span className="muted">—</span>}</td>
                  <td className="text-right font-serif text-base tabular-nums">
                    {formatScore(p.composite)}
                    {p.legacy_scores && (
                      <div className="font-sans">
                        <LegacyBadge />
                      </div>
                    )}
                  </td>
                  <td>
                    {top ? (
                      <span className="inline-flex flex-wrap items-center gap-1">
                        {venueName(top.target_id)} <LevelBadge level={top.level} />
                      </span>
                    ) : (
                      <span className="muted">—</span>
                    )}
                  </td>
                  <td className="text-right tabular-nums">{money.cost(p.cost_usd)}</td>
                  <td>
                    <PointActions ws={ws} point={p} onArchive={() => onArchive(p)} />
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
    </>
  );
}

/**
 * Export the points ticked in the list as one writing package (`POST …/papers:pack`, a zip in the
 * workspace's `papers/packs/`), in the order they are shown. Hidden while nothing is ticked and no
 * result is shown.
 */
function PackSelectionBar({ ws, points, onClear }: { ws: WorkspaceId; points: PointRow[]; onClear: () => void }) {
  const { t } = useT();
  const errorText = useErrorText();
  const toast = useToast();
  const exportPack = useExportPack(ws);
  const [result, setResult] = useState<PackResult | null>(null);
  const [failure, setFailure] = useState<string | null>(null);
  const [paper, setPaper] = useState(false);
  const batchVerify = useBatchVerify(ws);
  const batchArchive = useBatchArchive(ws);
  const confirmDrafts = useConfirmPoints(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const config = useConfig(ws);
  const [depth, setDepth] = useState<ExploreDepth | ''>('');
  const [refused, setRefused] = useState<{ id: string; text: string }[]>([]);
  const [confirmArchive, setConfirmArchive] = useState(false);
  const depthId = useId();
  const verifiable = points.filter(batchVerifiable);
  const archivable = points.filter((p) => p.status !== 'archived');
  const drafts = points.filter(confirmableDraft);
  const defaultDepth = config.data?.points?.verify_depth;
  const confirm = () => {
    if (readOnly) return;
    setFailure(null);
    setRefused([]);
    confirmDrafts.mutate(
      { points: drafts },
      {
        onSuccess: (res) => {
          if (res.confirmed.length) toast.push({ kind: 'success', message: t('web.points.batch.confirmed', { count: res.confirmed.length }) });
          setRefused(res.refused.map((r) => ({ id: r.id, text: errorText(r.error) })));
        },
        onError: (err) => setFailure(errorText(err)),
      },
    );
  };
  const verify = () => {
    if (readOnly) return;
    setFailure(null);
    setRefused([]);
    batchVerify.mutate(
      { points: verifiable, ...(depth ? { depth } : {}) },
      {
        onSuccess: (res) => {
          setRefused(res.refused.map((r) => ({ id: r.id, text: errorText(r.error) })));
          if (res.job) {
            toast.push({ kind: 'success', message: t('web.points.batch.verify_started', { count: res.queued.length, id: res.job.id }) });
          } else if (res.exploration && res.queued.length) {
            toast.push({ kind: 'info', message: t('web.points.batch.verify_by_exploration', { count: res.queued.length, id: res.exploration }) });
          } else if (res.queued.length) {
            toast.push({ kind: 'info', message: t('web.points.batch.verify_already', { count: res.queued.length }) });
          }
        },
        onError: (err) => setFailure(errorText(err)),
      },
    );
  };
  const archive = (choice: ArchiveChoice) => {
    if (readOnly) return;
    setFailure(null);
    setConfirmArchive(false);
    batchArchive.mutate({ points: archivable, choice }, {
      onSuccess: ({ failed, blocked }) => {
        if (failed.length) setFailure(t('web.points.batch.archive_failed', { ids: failed.join(', ') }));
        else toast.push({ kind: 'success', message: t(blocked ? 'web.points.batch.archived_blocked' : 'web.points.batch.archived', { count: archivable.length }) });
        if (!failed.length) onClear();
      },
      onError: (err) => setFailure(errorText(err)),
    });
  };
  if (points.length === 0 && !result && !failure) return null;
  const tooMany = points.length > PACK_MAX_POINTS;
  const unverified = points.filter((p) => !packVerified(p)).length;
  const run = () => {
    if (readOnly) return;
    setFailure(null);
    setResult(null);
    exportPack.mutate(
      { points: points.map((p) => p.id), zip: true },
      { onSuccess: (res) => setResult(res), onError: (err) => setFailure(errorText(err)) },
    );
  };
  const clear = () => {
    setResult(null);
    setFailure(null);
    onClear();
  };
  return (
    <section className="card mb-3 p-3" aria-label={t('web.point.section.writing_pack')} data-testid="pack-selection">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-medium">{t('web.points.pick.count', { count: points.length })}</span>
        <span className="inline-flex items-center gap-1">
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={verify}
            disabled={verifiable.length === 0 || batchVerify.isPending || readOnly}
            title={readOnly ? hint : undefined}
            aria-busy={batchVerify.isPending}
            data-testid="batch-verify"
          >
            {t('web.points.batch.verify', { count: verifiable.length })}
          </button>
          <label htmlFor={depthId} className="sr-only">
            {t('web.points.batch.depth')}
          </label>
          <select id={depthId} className="input w-auto py-1 text-xs" value={depth} onChange={(e) => setDepth(e.target.value as ExploreDepth | '')}>
            <option value="">{defaultDepth ? t('web.points.batch.depth_default', { depth: t(`web.explore.depth.${defaultDepth}`) }) : t('web.points.batch.depth_project')}</option>
            {(['quick', 'standard', 'deep'] as const).map((d) => (
              <option key={d} value={d}>
                {t(`web.explore.depth.${d}`)}
              </option>
            ))}
          </select>
        </span>
        {drafts.length > 0 && (
          <button
            type="button"
            className="btn btn-sm btn-primary"
            onClick={confirm}
            disabled={confirmDrafts.isPending || readOnly}
            title={readOnly ? hint : undefined}
            aria-busy={confirmDrafts.isPending}
            data-testid="batch-confirm"
          >
            {t('web.points.batch.confirm', { count: drafts.length })}
          </button>
        )}
        <button
          type="button"
          className="btn btn-sm btn-danger"
          onClick={() => setConfirmArchive(true)}
          disabled={archivable.length === 0 || batchArchive.isPending || readOnly}
          title={readOnly ? hint : undefined}
          aria-busy={batchArchive.isPending}
          data-testid="batch-archive"
        >
          {t('web.points.batch.archive', { count: archivable.length })}
        </button>
        <button
          type="button"
          className="btn btn-sm"
          onClick={run}
          disabled={points.length === 0 || tooMany || exportPack.isPending || readOnly}
          title={readOnly ? hint : undefined}
          aria-busy={exportPack.isPending}
        >
          {t('web.point.pack.export')}
        </button>
        <button type="button" className="btn btn-sm btn-primary" onClick={() => setPaper(true)} disabled={points.length === 0 || points.length > PAPER_MAX_POINTS || readOnly} title={readOnly ? hint : undefined}>
          {t('web.points.pick.start_paper')}
        </button>
        <button type="button" className="btn btn-sm btn-ghost" onClick={clear}>
          {t('web.points.pick.clear')}
        </button>
      </div>
      {tooMany && <p className={`mt-2 rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`}>{t('web.points.pick.too_many', { max: PACK_MAX_POINTS })}</p>}
      {unverified > 0 && !tooMany && (
        <p className={`mt-2 rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`} data-testid="pack-selection-unverified">
          {t('web.points.pick.unverified', { count: unverified })}
        </p>
      )}
      {failure && (
        <p role="alert" className={`mt-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
          {failure}
        </p>
      )}
      {refused.length > 0 && (
        <div role="alert" className={`mt-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="batch-refused">
          <p className="font-medium">{t('web.points.batch.refused', { count: refused.length })}</p>
          <ul className="mt-1 list-disc pl-5 text-xs">
            {refused.map((r) => (
              <li key={r.id}>
                <span className="font-mono">{r.id}</span>: {r.text}
              </li>
            ))}
          </ul>
        </div>
      )}
      {confirmArchive && (
        <ArchiveDialog
          ws={ws}
          title={t('web.points.batch.archive_title', { count: archivable.length })}
          submitLabel={t('web.points.batch.archive', { count: archivable.length })}
          count={archivable.length}
          notPassed={archivable.every((p) => failedCheck(p.status))}
          busy={batchArchive.isPending || readOnly}
          onClose={() => setConfirmArchive(false)}
          onArchive={archive}
        >
          <p>{t('web.points.batch.archive_body', { ids: archivable.map((p) => p.id).join(', ') })}</p>
        </ArchiveDialog>
      )}
      {result && <PackResultView ws={ws} result={result} />}
      {paper && (
        <NewPaperDialog
          ws={ws}
          points={points.map((p) => p.id)}
          defaultTitle={points.length === 1 ? points[0]!.title : ''}
          onClose={() => setPaper(false)}
        />
      )}
    </section>
  );
}

/** At most this many points per paper (`CreatePaperRequest.points`, server limit). */
const PAPER_MAX_POINTS = 50;

/** "+ Add research point" (plan §5.2.1): one sentence is enough; papers and a target are optional. */
function AddPointDialog({ ws, onClose }: { ws: WorkspaceId; onClose: () => void }) {
  const { t } = useT();
  const add = useAddPoint(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const venues = useVenues(ws);
  const venueName = useVenueName(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const navigate = useNavigate();
  const [idea, setIdea] = useState('');
  const [hypothesis, setHypothesis] = useState('');
  const [method, setMethod] = useState('');
  const [datasets, setDatasets] = useState('');
  const [papers, setPapers] = useState('');
  const [pdfs, setPdfs] = useState<File[]>([]);
  const [pdfProblem, setPdfProblem] = useState<string | null>(null);
  const [venue, setVenue] = useState('');
  const ids = { idea: useId(), hypothesis: useId(), method: useId(), datasets: useId(), papers: useId(), pdfs: useId(), venue: useId() };
  const { label } = useT();

  const onPdfs = (e: ChangeEvent<HTMLInputElement>) => {
    const picked = Array.from(e.target.files ?? []);
    const reason = pointPdfProblem(picked);
    setPdfProblem(reason ? label(`errors.points.pdf_rejected.reason.${reason}`) : null);
    setPdfs(reason ? [] : picked);
  };

  // One point per submit: a second click before the button is disabled (the PDFs are being read and
  // uploaded inside the mutation) must not add the point twice.
  const sending = useRef(false);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (readOnly || !idea.trim() || pdfProblem || add.isPending || sending.current) return;
    sending.current = true;
    const list = (text: string) =>
      text
        .split(/[\n,]+/)
        .map((x) => x.trim())
        .filter(Boolean);
    add.mutate(
      {
        idea: idea.trim(),
        hypothesis: hypothesis.trim() || undefined,
        method: method.trim() || undefined,
        datasets: list(datasets).length ? list(datasets) : undefined,
        papers: list(papers),
        files: pdfs,
        venue: venue || undefined,
        draft: true,
      },
      {
        onSuccess: (p) => {
          toast.push({ kind: 'success', message: t(p.status === 'draft' ? 'web.points.add.drafting' : 'web.points.add.done', { id: p.id }) });
          onClose();
          if (p.id) void navigate(`/w/${encodeURIComponent(ws)}/points/${encodeURIComponent(p.id)}`);
        },
        onSettled: () => {
          sending.current = false;
        },
      },
    );
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.points.add.title')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form="add-point" className="btn btn-primary" disabled={readOnly || !idea.trim() || Boolean(pdfProblem) || add.isPending} title={readOnly ? hint : undefined}>
            {t('web.points.add.submit')}
          </button>
        </>
      }
    >
      <form id="add-point" onSubmit={submit}>
        <Field label={t('web.points.add.idea')} htmlFor={ids.idea} hint={t('web.points.add.idea_hint')}>
          <textarea id={ids.idea} className="input min-h-20" value={idea} onChange={(e) => setIdea(e.target.value)} required rows={3} />
        </Field>
        <Field label={t('web.points.add.hypothesis')} htmlFor={ids.hypothesis}>
          <textarea id={ids.hypothesis} className="input" value={hypothesis} onChange={(e) => setHypothesis(e.target.value)} rows={2} />
        </Field>
        <Field label={t('web.points.add.method')} htmlFor={ids.method}>
          <textarea id={ids.method} className="input" value={method} onChange={(e) => setMethod(e.target.value)} rows={2} />
        </Field>
        <Field label={t('web.points.add.datasets')} htmlFor={ids.datasets} hint={t('web.points.add.datasets_hint')}>
          <input id={ids.datasets} className="input" value={datasets} onChange={(e) => setDatasets(e.target.value)} />
        </Field>
        <Field label={t('web.points.add.papers')} htmlFor={ids.papers} hint={t('web.points.add.papers_hint')}>
          <textarea id={ids.papers} className="input font-mono text-xs" value={papers} onChange={(e) => setPapers(e.target.value)} rows={2} />
        </Field>
        <Field label={t('web.points.add.pdfs')} htmlFor={ids.pdfs} hint={t('web.points.add.pdfs_hint', { max: MAX_POINT_PDFS })}>
          <input id={ids.pdfs} type="file" accept=".pdf,application/pdf" multiple onChange={onPdfs} />
        </Field>
        {pdfProblem && (
          <p role="alert" className="mb-2 text-sm text-red-700 dark:text-red-300">
            {pdfProblem}
          </p>
        )}
        <Field label={t('web.points.add.venue')} htmlFor={ids.venue}>
          <select id={ids.venue} className="input" value={venue} onChange={(e) => setVenue(e.target.value)}>
            <option value="">{t('web.points.add.venue_default')}</option>
            {(venues.data?.targets ?? []).map((target) => (
              <option key={target.id} value={target.id}>
                {venueName(target.id)}
              </option>
            ))}
          </select>
        </Field>
        <p className="muted text-xs">{t('web.points.add.after')}</p>
        {add.isError && (
          <p role="alert" className="mt-2 text-sm text-red-700 dark:text-red-300">
            {errorText(add.error)}
          </p>
        )}
      </form>
    </Dialog>
  );
}
