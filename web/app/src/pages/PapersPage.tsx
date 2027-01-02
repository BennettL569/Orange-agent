import { useState } from 'react';
import { Link, useParams } from 'react-router';
import type { Paper } from '@orange/sdk';
import { usePapers } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { PaperStatusBadge } from '../components/domain';
import { ExternalReviewDialog } from '../components/ExternalReviewDialog';
import { NewPaperDialog } from '../components/NewPaperDialog';
import { PaperTemplatesDialog } from '../components/PaperTemplates';
import { Badge, EmptyState, ErrorState, Loading, NotCurrentNotice, PageHeader, isPassingError } from '../components/ui';
import { useVenueName } from '../components/venueNames';
import { useT } from '../i18n/useT';
import { usePageTitle } from '../lib/usePageTitle';

/** Paper projects of the workspace (`orange paper list`): status, build, self-check, links to each paper. */
export function PapersPage() {
  const { ws = '' } = useParams();
  const { t } = useT();
  const [all, setAll] = useState(false);
  const [creating, setCreating] = useState(false);
  const [external, setExternal] = useState(false);
  const [templates, setTemplates] = useState(false);
  const papers = usePapers(ws, all);
  const { readOnly, hint } = useReadOnly(ws);
  usePageTitle(t('web.papers.title'), ws);
  const items = [...(papers.data ?? [])].sort((a, b) => b.id.localeCompare(a.id));
  const papersStale = papers.isError && Boolean(papers.data) && isPassingError(papers.error);

  return (
    <>
      <PageHeader
        title={t('web.papers.title')}
        subtitle={t('web.papers.subtitle')}
        actions={
          <>
            <label className="inline-flex items-center gap-2 text-sm">
              <input type="checkbox" checked={all} onChange={(e) => setAll(e.target.checked)} />
              {t('web.papers.show_archived')}
            </label>
            <button type="button" className="btn" onClick={() => setTemplates(true)}>
              {t('web.templates.open')}
            </button>
            <button type="button" className="btn" onClick={() => setExternal(true)} disabled={readOnly} title={readOnly ? hint : undefined}>
              {t('web.paper.external.button')}
            </button>
            <button type="button" className="btn btn-primary" onClick={() => setCreating(true)} disabled={readOnly} title={readOnly ? hint : undefined}>
              {t('web.papers.new')}
            </button>
          </>
        }
      />
      {papersStale && <NotCurrentNotice error={papers.error} onRetry={() => void papers.refetch()} className="mb-3" />}
      {papers.isPending ? (
        <Loading />
      ) : papers.isError && !papersStale ? (
        <ErrorState error={papers.error} onRetry={() => void papers.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState>{t('web.papers.empty')}</EmptyState>
      ) : (
        <PaperTable ws={ws} papers={items} />
      )}
      <p className="muted mt-4 text-xs">{t('web.papers.how')}</p>
      {creating && <NewPaperDialog ws={ws} points={[]} onClose={() => setCreating(false)} />}
      {templates && <PaperTemplatesDialog ws={ws} onClose={() => setTemplates(false)} />}
      {external && <ExternalReviewDialog ws={ws} onClose={() => setExternal(false)} />}
    </>
  );
}

function PaperTable({ ws, papers }: { ws: string; papers: Paper[] }) {
  const { t, label, formatDate } = useT();
  const venueName = useVenueName(ws);
  const base = `/w/${encodeURIComponent(ws)}`;
  return (
    <div className="card orange-scrollbar overflow-x-auto">
      <table className="data-table min-w-[800px]">
        <caption className="sr-only">{t('web.papers.title')}</caption>
        <thead>
          <tr>
            <th scope="col">{t('web.papers.col.id')}</th>
            <th scope="col">{t('web.papers.col.title')}</th>
            <th scope="col">{t('web.papers.col.status')}</th>
            <th scope="col">{t('web.papers.col.venue')}</th>
            <th scope="col">{t('web.papers.col.points')}</th>
            <th scope="col">{t('web.papers.col.build')}</th>
            <th scope="col">{t('web.papers.col.review')}</th>
            <th scope="col">{t('web.papers.col.updated')}</th>
          </tr>
        </thead>
        <tbody>
          {papers.map((p) => {
            const build = p.last_build;
            const review = p.last_review;
            const open = review ? review.open_blockers.filter((x) => !review.accepted.includes(x)).length : 0;
            return (
              <tr key={p.id} data-testid={`paper-row-${p.id}`}>
                <td className="font-mono text-xs whitespace-nowrap">{p.id}</td>
                <td className="max-w-sm">
                  <Link to={`${base}/papers/${encodeURIComponent(p.id)}`} className="font-medium">
                    {p.title}
                  </Link>
                  <div className="muted mt-0.5 text-xs">
                    {t(`web.paper.type.${p.type}`)} · {label(`papers.language.${p.paper_language}`)}
                  </div>
                </td>
                <td>
                  <PaperStatusBadge status={p.status} />
                </td>
                <td>{p.venue ? venueName(p.venue) : <span className="muted">—</span>}</td>
                <td className="font-mono text-xs">{p.points.length > 0 ? p.points.join(', ') : <span className="muted">—</span>}</td>
                <td>
                  {!build ? (
                    <span className="muted">{t('web.papers.never_built')}</span>
                  ) : build.ok ? (
                    <Badge tone="success">{t('web.papers.build_ok', { pages: build.pages ?? 0 })}</Badge>
                  ) : (
                    <Badge tone="danger">{t('web.papers.build_failed')}</Badge>
                  )}
                </td>
                <td>
                  {review ? (
                    <Badge tone={open > 0 ? 'danger' : 'success'}>{t('web.papers.review_round', { round: review.round, open })}</Badge>
                  ) : p.review_waived ? (
                    <Badge>{t('web.papers.review_waived')}</Badge>
                  ) : (
                    <span className="muted">—</span>
                  )}
                </td>
                <td className="muted text-xs whitespace-nowrap">{p.updated_at ? formatDate(p.updated_at) : '—'}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
