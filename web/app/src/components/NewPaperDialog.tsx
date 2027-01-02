import { useId, useState, type FormEvent } from 'react';
import { useNavigate } from 'react-router';
import type { PaperAuthorInput, PaperType, WorkspaceId } from '@orange/sdk';
import { useConfig, useCreatePaper, usePaperTemplates, useRuns, useStartPaperWriting, useVenues } from '../api/hooks';
import { useExperiments } from '../api/runsHooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { RunPicker, citableRuns } from './RunPicker';
import { useToast } from './Toasts';
import { Dialog, Field, TONE_CLASSES, useErrorText } from './ui';
import { useVenueName } from './venueNames';
import { VenueNotListed } from './VenueNotListed';

export const PAPER_TYPES: PaperType[] = ['empirical', 'survey', 'theory', 'position'];
const LANGUAGES = ['en', 'zh-CN'] as const;

/** Language of a new paper: the project's `paper_language`, normalized like core does. */
function defaultLanguage(value: string | undefined): 'en' | 'zh-CN' {
  return value && value.toLowerCase().startsWith('zh') ? 'zh-CN' : 'en';
}

/**
 * "Start a paper" from research points (`POST …/papers`, `orange paper new`), then — unless unticked —
 * the writing job (`POST …/papers/{pid}/write`): the outline comes first and waits for the user's
 * confirmation. Authors are people only (the server refuses Orange or a model as an author); their
 * names stay in `paper.toml` on this computer and are printed only in the PDF and the Word file.
 */
export function NewPaperDialog({
  ws,
  points,
  defaultTitle = '',
  onClose,
}: {
  ws: WorkspaceId;
  points: string[];
  defaultTitle?: string;
  onClose: () => void;
}) {
  const { t, label } = useT();
  const config = useConfig(ws);
  const venues = useVenues(ws);
  const venueName = useVenueName(ws);
  const create = useCreatePaper(ws);
  const write = useStartPaperWriting(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const navigate = useNavigate();
  const targets = venues.data?.targets ?? [];
  const primary = targets.find((x) => x.priority === 'primary')?.id ?? '';
  const others = (venues.data?.profiles ?? []).filter((p) => !targets.some((x) => x.id === p.id));
  const [title, setTitle] = useState(defaultTitle);
  const [type, setType] = useState<PaperType>('empirical');
  const [language, setLanguage] = useState<'en' | 'zh-CN' | null>(null);
  const [venue, setVenue] = useState<string | null>(null);
  const [picked, setPicked] = useState('');
  const [authors, setAuthors] = useState<PaperAuthorInput[]>([{ name: '', affiliation: '' }]);
  const [keywords, setKeywords] = useState('');
  const [startWriting, setStartWriting] = useState(true);
  const [pickedExperiments, setPickedExperiments] = useState<string[]>([]);
  const [pickedRuns, setPickedRuns] = useState<string[]>([]);
  const experiments = useExperiments(ws);
  const runs = useRuns(ws);
  const ids = { title: useId(), type: useId(), language: useId(), venue: useId(), template: useId(), keywords: useId(), authors: useId() };
  const chosenLanguage = language ?? defaultLanguage(config.data?.locale.paper_language);
  const titleHint = chosenLanguage === 'en' && /\p{Script=Han}/u.test(title);
  const chosenVenue = venue ?? primary;
  const templates = usePaperTemplates(ws, chosenVenue, chosenLanguage);
  const usable = (templates.data ?? []).filter((x) => x.languages.includes(chosenLanguage) && x.state === 'ready');
  const automatic = usable.find((x) => x.official) ?? usable.find((x) => x.layer === 'builtin');
  const template = usable.some((x) => x.id === picked) ? picked : '';
  const busy = create.isPending || write.isPending;

  const setAuthor = (i: number, patch: Partial<PaperAuthorInput>) =>
    setAuthors((prev) => prev.map((a, k) => (k === i ? { ...a, ...patch } : a)));

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (readOnly || !title.trim()) return;
    create.mutate(
      {
        title: title.trim(),
        type,
        paper_language: chosenLanguage,
        venue: chosenVenue || null,
        ...(template ? { template } : {}),
        points,
        authors: authors
          .map((a) => ({ name: a.name.trim(), affiliation: a.affiliation?.trim() || undefined }))
          .filter((a) => a.name),
        keywords: keywords
          .split(/[,，;；\n]+/)
          .map((k) => k.trim())
          .filter(Boolean),
        ...(pickedExperiments.length > 0 ? { experiments: pickedExperiments } : {}),
        ...(pickedRuns.length > 0 ? { runs: pickedRuns } : {}),
      },
      {
        onSuccess: (paper) => {
          const open = () => {
            onClose();
            void navigate(`/w/${encodeURIComponent(ws)}/papers/${encodeURIComponent(paper.id)}`);
          };
          if (!startWriting) {
            toast.push({ kind: 'success', message: t('web.paper.new.done', { id: paper.id }) });
            open();
            return;
          }
          write.mutate(
            { pid: paper.id },
            {
              onSuccess: (job) => {
                toast.push({ kind: 'success', message: t('web.paper.new.done_writing', { id: paper.id, job: job.id }) });
                open();
              },
              // the paper exists: open it and say why the writing job did not start
              onError: (err) => {
                toast.push({ kind: 'error', message: t('web.paper.new.write_failed', { id: paper.id, reason: errorText(err) }) });
                open();
              },
            },
          );
        },
      },
    );
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.paper.new.title')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form="new-paper" className="btn btn-primary" disabled={readOnly || !title.trim() || busy} title={readOnly ? hint : undefined} aria-busy={busy}>
            {t('web.paper.new.submit')}
          </button>
        </>
      }
    >
      <form id="new-paper" onSubmit={submit}>
        <p className="mb-3 text-sm" data-testid="new-paper-points">
          {points.length > 0 ? t('web.paper.new.points', { count: points.length, ids: points.join(', ') }) : t('web.paper.new.no_points')}
        </p>
        <Field
          label={t('web.paper.new.paper_title')}
          htmlFor={ids.title}
          hint={titleHint ? t('web.paper.new.title_language_hint') : undefined}
        >
          <input id={ids.title} className="input" value={title} onChange={(e) => setTitle(e.target.value)} required maxLength={500} />
        </Field>
        <div className="grid grid-cols-1 gap-x-3 sm:grid-cols-2">
          <Field label={t('web.paper.new.type')} htmlFor={ids.type} hint={t('web.paper.new.type_hint')}>
            <select id={ids.type} className="input" value={type} onChange={(e) => setType(e.target.value as PaperType)}>
              {PAPER_TYPES.map((x) => (
                <option key={x} value={x}>
                  {t(`web.paper.type.${x}`)}
                </option>
              ))}
            </select>
          </Field>
          <Field label={t('web.paper.new.language')} htmlFor={ids.language}>
            <select id={ids.language} className="input" value={chosenLanguage} onChange={(e) => setLanguage(e.target.value as 'en' | 'zh-CN')}>
              {LANGUAGES.map((x) => (
                <option key={x} value={x}>
                  {label(`papers.language.${x}`)}
                </option>
              ))}
            </select>
          </Field>
        </div>
        <Field
          label={t('web.paper.new.venue')}
          htmlFor={ids.venue}
          hint={
            <>
              {t('web.paper.new.venue_hint')} <VenueNotListed ws={ws} />
            </>
          }
        >
          <select id={ids.venue} className="input" value={chosenVenue} onChange={(e) => setVenue(e.target.value)}>
            <option value="">{t('web.paper.new.venue_none')}</option>
            {targets.map((x) => (
              <option key={x.id} value={x.id}>
                {venueName(x.id)} · {label(`venues.priority.${x.priority}`)}
              </option>
            ))}
            {others.length > 0 && (
              <optgroup label={t('web.paper.new.venue_other')}>
                {others.map((p) => (
                  <option key={p.id} value={p.id}>
                    {p.name}
                  </option>
                ))}
              </optgroup>
            )}
          </select>
        </Field>
        <Field label={t('web.paper.format.template')} htmlFor={ids.template}>
          <select id={ids.template} className="input" value={template} onChange={(e) => setPicked(e.target.value)}>
            <option value="">{automatic ? t('web.paper.new.template_auto', { name: automatic.name }) : t('web.paper.format.template_auto')}</option>
            {usable.map((x) => (
              <option key={x.id} value={x.id}>
                {x.name}
              </option>
            ))}
          </select>
        </Field>
        <fieldset className="mb-3" aria-describedby={`${ids.authors}-hint`}>
          <legend className="label">{t('web.paper.new.authors')}</legend>
          <ul className="grid gap-2">
            {authors.map((a, i) => (
              <li key={i} className="flex flex-wrap gap-2">
                <input
                  className="input min-w-0 flex-1"
                  value={a.name}
                  onChange={(e) => setAuthor(i, { name: e.target.value })}
                  aria-label={t('web.paper.new.author_name', { n: i + 1 })}
                  placeholder={t('web.paper.new.author_name_placeholder')}
                  maxLength={200}
                />
                <input
                  className="input min-w-0 flex-1"
                  value={a.affiliation ?? ''}
                  onChange={(e) => setAuthor(i, { affiliation: e.target.value })}
                  aria-label={t('web.paper.new.author_affiliation', { n: i + 1 })}
                  placeholder={t('web.paper.new.author_affiliation_placeholder')}
                  maxLength={300}
                />
                {authors.length > 1 && (
                  <button type="button" className="btn btn-sm btn-ghost" onClick={() => setAuthors((prev) => prev.filter((_, k) => k !== i))}>
                    {t('web.paper.new.author_remove', { n: i + 1 })}
                  </button>
                )}
              </li>
            ))}
          </ul>
          <button type="button" className="btn btn-sm mt-2" onClick={() => setAuthors((prev) => [...prev, { name: '', affiliation: '' }])}>
            {t('web.paper.new.author_add')}
          </button>
          <p id={`${ids.authors}-hint`} className="muted mt-1 text-xs">
            {t('web.paper.new.authors_hint')}
          </p>
        </fieldset>
        <Field label={t('web.paper.new.keywords')} htmlFor={ids.keywords} hint={t('web.paper.new.keywords_hint')}>
          <input id={ids.keywords} className="input" value={keywords} onChange={(e) => setKeywords(e.target.value)} />
        </Field>
        <details className="mb-3 rounded-md border border-stone-200 p-3 dark:border-stone-700">
          <summary className="cursor-pointer text-sm font-medium">{t('web.paper.new.data_title')}</summary>
          <p className="muted mt-2 text-xs">{t('web.paper.new.data_hint')}</p>
          <fieldset className="mt-2">
            <legend className="label">{t('web.paper.new.experiments')}</legend>
            {(experiments.data ?? []).length === 0 ? (
              <p className="muted text-xs">{t('web.runs.experiments.empty')}</p>
            ) : (
              <ul className="grid max-h-40 gap-1 overflow-y-auto text-sm">
                {(experiments.data ?? []).map((e) => (
                  <li key={e.id}>
                    <label className="inline-flex items-center gap-2">
                      <input
                        type="checkbox"
                        checked={pickedExperiments.includes(e.id)}
                        onChange={(ev) => setPickedExperiments((prev) => (ev.target.checked ? [...prev, e.id] : prev.filter((x) => x !== e.id)))}
                      />
                      <span className="font-mono text-xs">{e.id}</span>
                      <span className="muted text-xs">{e.title}</span>
                    </label>
                  </li>
                ))}
              </ul>
            )}
          </fieldset>
          <RunPicker
            legend={t('web.paper.new.runs')}
            runs={citableRuns(runs.data)}
            value={pickedRuns}
            onChange={setPickedRuns}
          />
        </details>
        <label className="inline-flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-1" checked={startWriting} onChange={(e) => setStartWriting(e.target.checked)} />
          <span>
            {t('web.paper.new.start_writing')}
            <span className="muted block text-xs">{t('web.paper.new.start_writing_hint')}</span>
          </span>
        </label>
        {create.isError && (
          <p role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
            {errorText(create.error)}
          </p>
        )}
      </form>
    </Dialog>
  );
}
