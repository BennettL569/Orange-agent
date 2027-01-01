import { useState } from 'react';
import { Link } from 'react-router';
import type { PaperDetail } from '@orange/sdk';
import { useT } from '../i18n/useT';
import { formatIssueText, where } from '../lib/paperText';
import { Section, TONE_CLASSES } from './ui';

const SHOWN = 5;

/** What the last build looks like: pages of the main text, what sticks out, figures and fonts (WRITING.md §6a). */
export function PaperFormat({ ws, paper }: { ws: string; paper: PaperDetail }) {
  const tr = useT();
  const { t } = tr;
  const [all, setAll] = useState(false);
  const format = paper.format;
  if (!format) return null;
  const { pages, issues = [], unchecked = [], more = 0 } = format;
  const shown = all ? issues : issues.slice(0, SHOWN);
  return (
    <Section title={t('web.paper.format.title')} id="paper-format">
      <div className="grid min-w-0 grid-cols-1 gap-2 text-sm" data-testid="paper-format">
        <p>
          {t(`papers.format.${format.verdict}`, {
            main: pages?.main ?? 0,
            total: pages?.total ?? 0,
            venue: format.venue?.name ?? '',
            limit: format.limit ?? 0,
            template: format.template ?? '',
          })}
        </p>
        {pages?.main != null && (
          <>
            {pages.main > (pages.text_end ?? 0) ? (
              <p>{t('papers.format.float_after', { page: pages.text_end ?? 0, main: pages.main })}</p>
            ) : (
              pages.used_percent != null && <p>{t('papers.format.page_used', { page: pages.text_end ?? 0, percent: pages.used_percent })}</p>
            )}
            <p className="muted text-xs">{t('papers.format.counted', { with_references: pages.with_references ?? 0, total: pages.total ?? 0 })}</p>
          </>
        )}
        {pages && (
          <>
            {shown.length > 0 && (
              <ul className="grid gap-1 text-xs" aria-label={t('web.paper.format.found')}>
                {shown.map((i, n) => (
                  <li key={n} className={`min-w-0 break-words rounded border px-2 py-1 ${TONE_CLASSES.warning}`}>
                    {formatIssueText(tr, i)}
                    {i.file && <span className="block font-mono opacity-80">{where(i)}</span>}
                    {i.kind === 'reference' && i.key && (
                      <Link to={`/w/${encodeURIComponent(ws)}/references`} className="block">
                        {t('web.paper.refs.library_link')}
                      </Link>
                    )}
                  </li>
                ))}
              </ul>
            )}
            {shown.length < issues.length && (
              <div>
                <button type="button" className="btn btn-sm btn-ghost" onClick={() => setAll(true)}>
                  {t('web.paper.format.show_more', { count: issues.length - shown.length })}
                </button>
              </div>
            )}
            {more > 0 && shown.length === issues.length && <p className="muted text-xs">{t('papers.format.more', { count: more })}</p>}
            {unchecked.map((name) => (
              <p key={name} className={`rounded border px-2 py-1 text-xs ${TONE_CLASSES.warning}`}>
                {t(`papers.format.unchecked.${name}`)}
              </p>
            ))}
            {issues.length === 0 && unchecked.length === 0 && <p>{t('papers.format.clean')}</p>}
            <p className="muted text-xs">{t('papers.format.not_checked')}</p>
          </>
        )}
      </div>
    </Section>
  );
}
