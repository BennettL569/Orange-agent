import { useState } from 'react';
import { Link } from 'react-router';
import type { JudgementTable, MyRating, PointRating, RatingAnswer, WorkspaceId } from '@orange/sdk';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { showsOrangesView, useMarkScoresSeen } from '../lib/scoresSeen';
import { Badge } from './ui';
import { ConclusionBadge } from './domain';
import { RatingDialog } from './RatingDialog';
import { useVenueName } from './venueNames';

/** One answer of the user with its words and Orange's conclusion at that time. */
export function RatingLines({ rating, changed = false }: { rating: PointRating; changed?: boolean }) {
  const { t, formatDate } = useT();
  return (
    <div className="grid gap-1 [overflow-wrap:anywhere]">
      <p className="flex flex-wrap items-center gap-x-2 gap-y-1">
        <strong>{t(`points.rating.answer.${rating.answer}`)}</strong>
        <span className="muted">{formatDate(rating.ts, { year: 'numeric', month: 'short', day: 'numeric' })}</span>
        <Badge>{t(rating.not_blind ? `points.rating.not_blind.${rating.not_blind}` : 'points.rating.blind')}</Badge>
        {changed && <Badge tone="warning">{t('points.rating.changed')}</Badge>}
      </p>
      {rating.reason && <p>{t('web.rate.why', { text: rating.reason })}</p>}
      {rating.known_work && <p>{t('web.rate.work', { text: rating.known_work })}</p>}
      <p className="flex flex-wrap items-center gap-2">
        <span className="muted">{t('web.rate.orange_then')}</span>
        <ConclusionBadge value={rating.orange.conclusion} />
      </p>
    </div>
  );
}

const FIRST = 10;

/** The user's ratings, newest first, one per research point; each can be changed in place. `shown`: not folded. */
export function MyRatings({ ws, ratings, shown }: { ws: WorkspaceId; ratings: readonly MyRating[]; shown: boolean }) {
  const { t } = useT();
  const { readOnly, hint } = useReadOnly(ws);
  const [all, setAll] = useState(false);
  const [changing, setChanging] = useState<string | null>(null);
  const rows = all ? ratings : ratings.slice(0, FIRST);
  // after a rollback a point can be offered again
  useMarkScoresSeen(ws, shown ? rows.filter(({ rating }) => showsOrangesView(rating.orange.composite, rating.orange.conclusion)).map(({ id }) => id) : []);
  if (ratings.length === 0) return <p className="text-sm">{t('web.rate.none')}</p>;
  return (
    <div className="grid gap-3 text-sm">
      <ul className="grid gap-3">
        {rows.map(({ id, title, changed, rating }) => (
          <li key={id} className="flex flex-wrap items-start justify-between gap-2 border-b border-stone-200/70 pb-3 dark:border-stone-800" data-testid={`my-rating-${id}`}>
            <div className="grid min-w-0 flex-1 basis-64 gap-1">
              <Link className="font-medium [overflow-wrap:anywhere]" to={`/w/${encodeURIComponent(ws)}/points/${encodeURIComponent(id)}`}>
                <span className="font-mono text-xs">{id}</span> {title}
              </Link>
              <RatingLines rating={rating} changed={changed} />
            </div>
            <button type="button" className="btn btn-sm" disabled={readOnly} title={readOnly ? hint : undefined} aria-label={t('web.rate.change_aria', { id })} onClick={() => setChanging(id)}>
              {t('web.rate.change')}
            </button>
          </li>
        ))}
      </ul>
      {!all && ratings.length > FIRST && (
        <button type="button" className="btn btn-sm justify-self-start" onClick={() => setAll(true)}>
          {t('web.rate.show_all', { count: ratings.length })}
        </button>
      )}
      <p className="muted text-xs">{t('points.rating.in_project')}</p>
      {changing && <RatingDialog ws={ws} pid={changing} onClose={() => setChanging(null)} />}
    </div>
  );
}

/** With fewer blind ratings the table says that it shows nothing reliable. */
const ENOUGH_RATINGS = 30;
const ANSWERS: readonly RatingAnswer[] = ['worth', 'not_worth', 'unsure'];

/** The venue the table is about, as the headings name it; none: no target is chosen. */
export function useTableHeading(ws: WorkspaceId, table: JudgementTable): string {
  const { t } = useT();
  const venueName = useVenueName(ws);
  return table.target ? t('points.rating.table.heading', { target: venueName(table.target) }) : t('points.rating.table.heading_no_target');
}

/** Blind answers next to Orange's conclusions: counts only, no measure of agreement. */
export function RatingTable({ ws, table }: { ws: WorkspaceId; table: JudgementTable }) {
  const { t, label } = useT();
  const venueName = useVenueName(ws);
  const heading = useTableHeading(ws, table);
  const groups = [true, false].map((checked) => ({ checked, rows: table.rows.filter((row) => row.checked === checked) })).filter((group) => group.rows.length > 0);
  return (
    <div className="grid gap-3 text-sm">
      <p>{table.target ? t('points.rating.table.compared', { target: venueName(table.target) }) : t('points.rating.table.compared_no_target')}</p>
      {groups.length > 0 && (
        <div className="orange-scrollbar overflow-x-auto">
          <table className="data-table max-w-2xl" data-testid="rating-table">
            <caption className="sr-only">{heading}</caption>
            <thead>
              <tr>
                <td />
                {ANSWERS.map((answer) => (
                  <th key={answer} scope="col" className="text-right">
                    {t(`points.rating.answer.${answer}`)}
                  </th>
                ))}
              </tr>
            </thead>
            {groups.map(({ checked, rows }) => (
              <tbody key={String(checked)}>
                <tr>
                  <th scope="rowgroup" colSpan={4} className="text-left font-semibold">
                    {t(checked ? 'points.rating.table.checked' : 'points.rating.table.early')}
                  </th>
                </tr>
                {rows.map((row) => (
                  <tr key={row.conclusion}>
                    <th scope="row" className="pl-4 text-left font-normal">
                      {label(`points.conclusion.${row.conclusion}`)}
                    </th>
                    {ANSWERS.map((answer) => (
                      <td key={answer} className="text-right tabular-nums">
                        {row[answer]}
                      </td>
                    ))}
                  </tr>
                ))}
              </tbody>
            ))}
          </table>
        </div>
      )}
      <p>
        {t('points.rating.table.count', { count: table.n })} {table.n < ENOUGH_RATINGS && t('points.rating.table.few')}
      </p>
      {table.n > 0 && <p>{t('points.rating.table.first_answer')}</p>}
      {Object.values(table.excluded).some((count) => count > 0) && <p className="muted text-xs">{t('points.rating.table.not_counted', table.excluded)}</p>}
    </div>
  );
}
