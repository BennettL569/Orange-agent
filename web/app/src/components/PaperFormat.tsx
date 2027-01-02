import { useRef, useState } from 'react';
import { Link } from 'react-router';
import type { PaperDetail, PaperFormatIssue } from '@orange/sdk';
import { useT } from '../i18n/useT';
import { useRedrawChart } from '../api/resultsHooks';
import { useReadOnly } from '../api/useReadOnly';
import { formatIssueText, formatSentence, noteText, where } from '../lib/paperText';
import { PaperFormatDialog } from './PaperFormatDialog';
import { NamesLine, PlaceList } from './PaperNames';
import { AddTemplateDialog, TemplateReport } from './PaperTemplates';
import { Section, TONE_CLASSES, useErrorText } from './ui';

const SHOWN = 5;

/**
 * What the last build looks like: its pages and the page limit, what sticks out, figures and fonts, and the
 * dialog that changes venue, template and limit (WRITING.md §6a, §6b). `canChange`: no job of the paper runs.
 */
export function PaperFormat({ ws, paper, canChange }: { ws: string; paper: PaperDetail; canChange: boolean }) {
  const tr = useT();
  const { t } = tr;
  const { readOnly, hint } = useReadOnly(ws);
  const [all, setAll] = useState(false);
  const [dialog, setDialog] = useState<'change' | 'link' | 'add' | null>(null);
  const format = paper.format;
  const { pages, issues = [], unchecked = [], more = 0, places = [], more_places: morePlaces = 0 } = format ?? {};
  const names = paper.author_names ?? format?.author_names;
  // the user's own template: what is wrong, where to correct it, and “Try again”
  const broken = format?.verdict === 'template_not_ready' && format.template_layer === 'user' ? format.template : null;
  const searched = Boolean(names?.case.startsWith('omitted'));
  const shown = all ? issues : issues.slice(0, SHOWN);
  const venue = format?.venue?.name ?? '';
  // without a readable paper.toml there is nothing to change safely
  const disabled = readOnly || !canChange || Boolean(paper.toml_error);
  const open = (what: 'change' | 'link' | 'add', text: string) => (
    <button type="button" className="btn btn-sm" disabled={disabled} title={readOnly ? hint : undefined} onClick={() => setDialog(what)}>
      {text}
    </button>
  );
  return (
    <Section title={t('web.paper.format.title')} id="paper-format">
      <div className="grid min-w-0 grid-cols-1 gap-2 text-sm" data-testid="paper-format">
        {format ? (
          <p className={format.state === 'failed' ? 'font-semibold text-red-700 dark:text-red-300' : undefined}>{formatSentence(tr, format)}</p>
        ) : (
          <p className="muted">{t('web.paper.format.not_built')}</p>
        )}
        {format?.own_limit && (
          <p>{t('papers.format.own_limit', { limit: format.limit ?? 0, venue, profile: format.profile_limit ?? 'none' })}</p>
        )}
        {format?.verdict === 'template_not_linked' && format.template_layer === 'project' && (
          <p>{t('papers.format.link_by_hand', { venue, id: format.venue?.id ?? '' })}</p>
        )}
        {pages?.main != null && (
          <>
            {pages.main > (pages.text_end ?? 0)
              ? !format?.text_within && <p>{t('papers.format.float_after', { page: pages.text_end ?? 0, main: pages.main })}</p>
              : pages.used_percent != null && <p>{t('papers.format.page_used', { page: pages.text_end ?? 0, percent: pages.used_percent })}</p>}
            <p className="muted text-xs">
              {t('papers.format.counted', {
                with_references: pages.with_references ?? 0,
                total: pages.total ?? 0,
                counts: format?.counts ?? 'main_text',
                uncounted: format?.uncounted?.join(t('points.view.list_separator')) || 'none',
              })}
            </p>
          </>
        )}
        {broken && <TemplateReport ws={ws} id={broken} />}
        {names && <NamesLine names={names} />}
        <div className="flex flex-wrap items-center gap-2">
          {format?.verdict === 'template_not_linked' && format.template_layer === 'user' && open('link', t('web.paper.format.link', { venue }))}
          {format?.verdict === 'no_venue' && open('change', t('web.paper.format.choose_venue'))}
          {format?.verdict === 'no_limit' && open('change', t('web.paper.format.set_limit'))}
          {open('change', t('web.paper.format.change'))}
          {['general_template', 'template_missing'].includes(format?.verdict ?? '') && open('add', t('web.paper.format.add_template', { venue: venue || 'none' }))}
          {format?.verdict === 'counts_unknown' && format.venue && (
            <Link to={`/w/${encodeURIComponent(ws)}/venues/${format.venue.id}`}>{t('web.paper.format.say_in_profile')}</Link>
          )}
          {format?.verdict === 'general_template' && format.venue?.url && (
            <a href={format.venue.url} target="_blank" rel="noreferrer noopener" className="text-xs">
              {t('web.paper.format.template_source', { venue })}
            </a>
          )}
        </div>
        {(broken ? [] : (format?.open_places ?? [])).map((note) => (
          <p key={note.code} className={`break-words rounded border px-2 py-1 text-xs ${TONE_CLASSES.warning}`}>
            {noteText(tr, note)}
          </p>
        ))}
        {pages && (
          <>
            <PlaceList places={places} more={morePlaces} />
            {shown.length > 0 && (
              <ul className="grid gap-1 text-xs" aria-label={t('web.paper.format.found')}>
                {shown.map((i, n) => (
                  <li key={n} className={`min-w-0 break-words rounded border px-2 py-1 ${TONE_CLASSES.warning}`}>
                    {formatIssueText(tr, i)}
                    {i.code === 'title_suppressed' && <span className="ml-2">{open('change', t('web.paper.format.short_title_set'))}</span>}
                    {i.file && <span className="block font-mono opacity-80">{where(i)}</span>}
                    {i.chart && <RedrawChart key={i.chart.name} ws={ws} chart={i.chart} disabled={readOnly || !canChange} hint={readOnly ? hint : undefined} />}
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
            {searched && places.length === 0 && !unchecked.some((name) => name === 'names' || name === 'authors') && <p>{t('papers.names.clean')}</p>}
            <p className="muted text-xs">{t('papers.format.not_checked')}</p>
            {searched && <p className="muted text-xs">{t('papers.names.not_checked')}</p>}
          </>
        )}
      </div>
      {dialog === 'add' && <AddTemplateDialog ws={ws} venue={format?.venue?.id} paper={paper} onClose={() => setDialog(null)} />}
      {dialog && dialog !== 'add' && <PaperFormatDialog ws={ws} paper={paper} link={dialog === 'link'} onClose={() => setDialog(null)} />}
    </Section>
  );
}

/** Draws a chart of Orange again, as wide as the paper prints it, and then says so. */
function RedrawChart({ ws, chart, disabled, hint }: { ws: string; chart: NonNullable<PaperFormatIssue['chart']>; disabled: boolean; hint?: string }) {
  const { t } = useT();
  const errorText = useErrorText();
  const redraw = useRedrawChart(ws);
  const said = useRef<HTMLSpanElement>(null); // takes the focus: the button that had it is gone afterwards
  const offered = chart.state === 'redraw';
  const papers = chart.papers ?? [];
  const draw = () => {
    if (!redraw.isPending) redraw.mutate({ name: chart.name, width_mm: chart.width_mm }, { onSuccess: () => said.current?.focus() });
  };
  return (
    <span className="block">
      {offered && papers.length > 0 && (
        <span className="mt-1 block">{t('papers.format.chart_papers', { papers: papers.join(t('points.view.list_separator')) })}</span>
      )}
      {offered && (
        <button type="button" className="btn btn-sm mt-1" disabled={disabled} title={hint} aria-busy={redraw.isPending} onClick={draw}>
          {t('web.paper.format.redraw', { width: chart.width_mm ?? 'none' })}
        </button>
      )}
      <span ref={said} tabIndex={-1} role="status" className="block outline-none">
        {redraw.isSuccess && !offered && t('web.paper.format.redrawn', { width: redraw.variables.width_mm ?? 'none' })}
      </span>
      {redraw.isError && (
        <span role="alert" className="mt-1 block text-red-700 dark:text-red-300">
          {errorText(redraw.error)}
        </span>
      )}
    </span>
  );
}
