import { useId, useState, type FormEvent } from 'react';
import type { PageCount, PaperDetail, PaperFormatRequest } from '@orange/sdk';
import { usePaperTemplates, useSetPaperFormat, useVenueProfile, useVenues } from '../api/hooks';
import { useT } from '../i18n/useT';
import { getPath } from '../lib/profileForm';
import { useToast } from './Toasts';
import { VenueNotListed } from './VenueNotListed';
import { Dialog, Field, TONE_CLASSES, useErrorText } from './ui';

export const PAGE_COUNTS: PageCount[] = ['main_text', 'with_references', 'all'];

/**
 * Venue, template, author names, page limit and short title of a paper (`PUT …/papers/{pid}/format`). Only what was changed here is sent, with
 * the hash of the paper.toml that was shown: what was not touched follows the file when that is changed meanwhile.
 * `link`: opened to mark the template as the official one.
 */
export function PaperFormatDialog({ ws, paper, link = false, onClose }: { ws: string; paper: PaperDetail; link?: boolean; onClose: () => void }) {
  const { t } = useT();
  const venues = useVenues(ws);
  const save = useSetPaperFormat(ws, paper.id);
  const toast = useToast();
  const errorText = useErrorText();
  const own = paper.page_limit?.own ? paper.page_limit : undefined;
  const saved = {
    venue: paper.venue ?? '',
    template: paper.template ?? '',
    limit: own?.pages ? String(own.pages) : '',
    shortTitle: paper.toml?.format?.short_title ?? '',
    names: paper.toml?.format?.names ?? 'auto',
  };
  const [typed, setTyped] = useState<{ venue?: string; limit?: string; shortTitle?: string; names?: string }>({});
  const { venue, limit, shortTitle, names } = { ...saved, ...typed };
  const [picked, setPicked] = useState<string | null>(null);
  const [official, setOfficial] = useState(link);
  const [counting, setCounting] = useState<PageCount | null>(null);
  const ids = { venue: useId(), template: useId(), limit: useId(), counts: useId(), shortTitle: useId(), names: useId() };

  const templates = usePaperTemplates(ws, venue, paper.paper_language);
  const profile = useVenueProfile(ws, venue || null);
  const listed = templates.data ?? [];
  // another venue proposes its own template; otherwise the paper keeps the one it has
  const template = picked ?? (venue !== saved.venue ? listed.find((x) => x.official)?.id : undefined) ?? saved.template;
  const chosen = listed.find((x) => x.id === template);
  const canLink = Boolean(venue && chosen?.layer === 'user' && !chosen.official);
  const fromProfile = Number(getPath(profile.data?.profile, 'length.pages')) || null;
  const stated = (getPath(profile.data?.profile, 'length.counts') as PageCount | undefined) ?? null;
  const reviewers = getPath(profile.data?.profile, 'author_names') as string | undefined;
  const pages = limit.trim() ? Number(/^\d+$/.test(limit.trim()) ? limit : NaN) : null;
  const badLimit = pages !== null && !(pages >= 1 && pages <= 1000);
  // the paper's own rule stays, but a new limit for a new venue counts as that venue does (so does the server)
  const kept = venue === saved.venue || limit.trim() === saved.limit ? own?.counts : undefined;
  const counts = counting ?? kept ?? stated ?? 'main_text';
  const shown = pages === null ? (stated ?? '') : counts;
  const loading = templates.isPending || (Boolean(venue) && profile.isPending);

  const changes: PaperFormatRequest = {
    ...(venue !== saved.venue ? { venue: venue || null } : {}),
    ...(template !== saved.template ? { template: template || null } : {}),
    ...(limit.trim() !== saved.limit || (pages !== null && counts !== own?.counts)
      ? { page_limit: pages, ...(pages !== null ? { page_limit_counts: counts } : {}) }
      : {}),
    ...(names !== saved.names ? { names: names as PaperFormatRequest['names'] } : {}),
    ...(shortTitle.trim() !== saved.shortTitle ? { short_title: shortTitle.trim() || null } : {}),
  };
  const linking = canLink && official;
  const changed = Object.keys(changes).length > 0;
  const nothing = !linking && !changed;

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (badLimit || loading || nothing) return;
    save.mutate(
      {
        changes: changed ? { ...changes, toml_sha256: paper.toml_file_sha256 } : undefined,
        link: linking && chosen ? { template: chosen.id, venues: [...chosen.venues, venue] } : undefined,
      },
      {
        onSuccess: () => {
          toast.push({ kind: 'success', message: t(changed ? 'web.paper.format.saved' : 'web.paper.format.linked') });
          onClose();
        },
      },
    );
  };

  const profiles = venues.data?.profiles ?? [];
  const venueName = profiles.find((p) => p.id === venue)?.name ?? venue;
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.paper.format.dialog')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form="paper-format-form" className="btn btn-primary" disabled={badLimit || loading || nothing || save.isPending} aria-busy={save.isPending}>
            {t('common.save')}
          </button>
        </>
      }
    >
      <form id="paper-format-form" onSubmit={submit}>
        <Field label={t('web.paper.format.venue')} htmlFor={ids.venue} hint={<VenueNotListed ws={ws} />}>
          <select
            id={ids.venue}
            className="input"
            value={venue}
            onChange={(e) => {
              setTyped({ ...typed, venue: e.target.value });
              setPicked(null);
            }}
          >
            <option value="">{t('web.paper.new.venue_none')}</option>
            {venue && !profiles.some((p) => p.id === venue) && <option value={venue}>{venue}</option>}
            {profiles.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </Field>
        <Field label={t('web.paper.format.template')} htmlFor={ids.template}>
          <select id={ids.template} className="input" value={template} onChange={(e) => setPicked(e.target.value)}>
            {!chosen && <option value={template}>{template ? t('web.paper.format.template_missing', { template }) : t('web.paper.format.template_auto')}</option>}
            {listed.map((x) => (
              <option key={x.id} value={x.id} disabled={!x.languages.includes(paper.paper_language) || x.state !== 'ready'}>
                {x.official ? t('web.paper.format.template_for', { name: x.name, venue: venueName }) : x.name}
                {x.state !== 'ready' && ` (${t(`papers.template.state.${x.state}`)})`}
              </option>
            ))}
          </select>
        </Field>
        {canLink && (
          <label className="mb-3 inline-flex items-start gap-2 text-sm">
            <input type="checkbox" className="mt-1" checked={official} onChange={(e) => setOfficial(e.target.checked)} />
            {t('web.paper.format.link', { venue: venueName })}
          </label>
        )}
        <Field label={t('web.paper.format.names')} htmlFor={ids.names} hint={t('web.paper.format.names_hint')}>
          <select id={ids.names} className="input" value={names} onChange={(e) => setTyped({ ...typed, names: e.target.value })}>
            <option value="auto">{t('web.paper.format.names_auto', { state: venue ? (reviewers ?? 'not_stated') : 'none', venue: venueName })}</option>
            <option value="print">{t('web.paper.format.names_print')}</option>
            <option value="omit">{t('web.paper.format.names_omit')}</option>
          </select>
        </Field>
        <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
          <Field
            label={t('web.paper.format.limit')}
            htmlFor={ids.limit}
            hint={badLimit ? t('web.paper.format.limit_bad') : t('web.paper.format.limit_hint', { pages: fromProfile ?? 'none', venue: venue ? 'yes' : 'none' })}
          >
            <input id={ids.limit} className="input" inputMode="numeric" value={limit} aria-invalid={badLimit} onChange={(e) => setTyped({ ...typed, limit: e.target.value })} />
          </Field>
          <Field label={t('web.paper.format.counts')} htmlFor={ids.counts}>
            <select
              id={ids.counts}
              className="input disabled:opacity-60"
              value={shown}
              disabled={pages === null}
              onChange={(e) => setCounting(e.target.value as PageCount)}
            >
              {shown === '' && <option value="">{t('web.venues.not_stated')}</option>}
              {PAGE_COUNTS.map((x) => (
                <option key={x} value={x}>
                  {t(`venues.page_count.${x}`)}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <Field
          label={t('web.paper.format.short_title')}
          htmlFor={ids.shortTitle}
          hint={chosen && !chosen.short_title ? t('web.paper.format.short_title_no_place') : undefined}
        >
          <input id={ids.shortTitle} className="input" maxLength={100} value={shortTitle} onChange={(e) => setTyped({ ...typed, shortTitle: e.target.value })} />
        </Field>
        <p className="muted text-xs">{t('web.paper.format.note')}</p>
        {venue !== saved.venue && paper.last_review && <p className="mt-1 text-xs">{t('web.paper.format.review_note')}</p>}
        {save.isError && (
          <p role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
            {errorText(save.error)}
          </p>
        )}
      </form>
    </Dialog>
  );
}
