import { useId, useRef, useState, type FormEvent } from 'react';
import type { PaperDetail, PaperTemplate, PaperTemplateSample } from '@orange/sdk';
import { isApiError } from '@orange/sdk';
import { useBuildPaper, useChangeTemplates, usePaperTemplate, usePaperTemplates, useSetPaperFormat, useVenues } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { issueText, joined, noteText, where } from '../lib/paperText';
import { readTemplateFolder, readTemplateZip, type TemplateProblem, type TemplateSource } from '../lib/templateFiles';
import { useClient } from '../services';
import { useToast } from './Toasts';
import { VenueNotListed } from './VenueNotListed';
import { Badge, Dialog, ErrorState, Field, Loading, NotCurrentNotice, TONE_CLASSES, useErrorText } from './ui';

/** The LaTeX templates of this computer and the project (WRITING.md §5a): what is there, what Orange found in one. */
export function PaperTemplatesDialog({ ws, onClose }: { ws: string; onClose: () => void }) {
  const { t } = useT();
  const { readOnly, hint } = useReadOnly(ws);
  const templates = usePaperTemplates(ws, '', 'en');
  const [adding, setAdding] = useState(false);
  if (adding) return <AddTemplateDialog ws={ws} onClose={() => setAdding(false)} />;
  return (
    <Dialog
      open
      wide
      onClose={onClose}
      title={t('web.templates.title')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.close')}
          </button>
          <button type="button" className="btn btn-primary" disabled={readOnly} title={readOnly ? hint : undefined} onClick={() => setAdding(true)}>
            {t('web.templates.add')}
          </button>
        </>
      }
    >
      <p className="muted mb-3 text-sm">{t('web.templates.intro')}</p>
      {templates.isError && templates.data && <NotCurrentNotice error={templates.error} onRetry={() => void templates.refetch()} className="mb-3" />}
      {templates.data ? (
        <ul className="grid gap-2">
          {templates.data.map((x) => (
            <TemplateRow key={`${x.layer}/${x.id}`} ws={ws} template={x} readOnly={readOnly} />
          ))}
        </ul>
      ) : templates.isPending ? (
        <Loading />
      ) : (
        <ErrorState error={templates.error} onRetry={() => void templates.refetch()} />
      )}
    </Dialog>
  );
}

function TemplateRow({ ws, template: x, readOnly }: { ws: string; template: PaperTemplate; readOnly: boolean }) {
  const { t, label } = useT();
  const { remove } = useChangeTemplates(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [open, setOpen] = useState(false);
  const [asking, setAsking] = useState(false);
  const venues = useVenues(ws).data?.profiles ?? [];
  const names = x.venues.map((id) => venues.find((p) => p.id === id)?.name ?? id);
  return (
    <li className="min-w-0 rounded-md border border-stone-200 p-3 dark:border-stone-700" data-testid={`template-${x.id}`}>
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="min-w-0 break-words font-medium">{x.name}</span>
        {x.imported && <Badge tone={x.state === 'ready' ? 'success' : 'warning'}>{t(`papers.template.state.${x.state}`)}</Badge>}
        <span className="muted text-xs">
          {[x.languages.map((l) => label(`papers.language.${l}`)).join(', '), t(`papers.template.layer.${x.layer}`) + (x.hides_user_template ? t('papers.template.hides') : '')].join(' · ')}
        </span>
        <span className="ml-auto flex gap-2">
          {x.imported && (
            <button type="button" className="btn btn-sm" aria-expanded={open} aria-label={t('web.templates.details_of', { name: x.name })} onClick={() => setOpen(!open)}>
              {t('web.templates.details')}
            </button>
          )}
          {x.layer === 'user' && !asking && (
            <button type="button" className="btn btn-sm btn-ghost" disabled={readOnly} aria-label={t('web.templates.delete_of', { name: x.name })} onClick={() => setAsking(true)}>
              {t('web.templates.delete')}
            </button>
          )}
        </span>
      </div>
      {names.length > 0 && <p className="mt-1 text-xs">{t('papers.template.venues', { venues: names.join(', ') })}</p>}
      {asking && (
        <div role="alert" className={`mt-2 flex flex-wrap items-center gap-2 rounded border px-2 py-1 text-sm ${TONE_CLASSES.warning}`}>
          {remove.isError ? errorText(remove.error) : t('papers.template.confirm_remove', { id: x.name, papers: x.papers?.join(', ') || 'none' })}
          <button
            type="button"
            className="btn btn-sm"
            disabled={remove.isPending}
            onClick={() =>
              remove.mutate(x.id, {
                onSuccess: ({ papers }) =>
                  toast.push({ kind: papers.length ? 'info' : 'success', message: papers.length ? t('papers.template.was_used', { papers: papers.join(', ') }) : t('web.templates.deleted', { name: x.name }) }),
              })
            }
          >
            {t('web.templates.delete')}
          </button>
          <button type="button" className="btn btn-sm btn-ghost" onClick={() => setAsking(false)}>
            {t('common.cancel')}
          </button>
        </div>
      )}
      {open && (
        <div className="mt-3">
          <TemplateReport ws={ws} id={x.id} />
        </div>
      )}
    </li>
  );
}

/** Whether the sample builds, what is in its PDF, and what to look at. */
export function TemplateReport({ ws, id }: { ws: string; id: string }) {
  const tr = useT();
  const { t } = tr;
  const client = useClient();
  const { readOnly, hint } = useReadOnly(ws);
  const found = usePaperTemplate(ws, id);
  const { tryAgain } = useChangeTemplates(ws);
  const errorText = useErrorText();
  if (!found.data) return found.isPending ? <Loading /> : <ErrorState error={found.error} onRetry={() => void found.refetch()} />;
  const { template, report } = found.data;
  if (!report) return <p className="muted text-sm">{t('papers.template.by_hand')}</p>;
  const { trial } = report;
  const ready = template.state === 'ready';
  const parts = (names: string[] = []) => joined(tr, names.map((x) => t(`papers.template.part.${x}`)));
  const unused = report.unused ?? [];
  const copy = (
    <button type="button" className="btn btn-sm" onClick={() => void navigator.clipboard?.writeText(report.main)}>
      {t('web.templates.copy_path')}
    </button>
  );
  return (
    <div className="grid min-w-0 grid-cols-1 gap-2 text-sm" data-testid="template-report">
      <p className={`rounded border px-2 py-1 font-semibold ${TONE_CLASSES[ready ? 'success' : 'danger']}`}>
        {ready ? t('papers.template.ok', { pages: trial.pages ?? 0, columns: String(trial.columns ?? 1) }) : t(`papers.template.state.${template.state}`)}
      </p>
      {report.pdf && (
        <p>
          <a href={client.paperTemplateSampleUrl(ws, id)} target="_blank" rel="noopener noreferrer" className="mr-2 font-medium">
            {t('web.templates.open_sample')}
          </a>
          {ready && t('papers.template.compare')}
        </p>
      )}
      {!ready && (
        <>
          {(trial.errors ?? []).length > 0 && (
            <ul className="grid gap-1 text-xs">
              {trial.errors!.map((e, n) => (
                <li key={n} className="min-w-0 break-words">
                  {e.file && <span className="font-mono">{where(e)}: </span>}
                  {issueText(tr, e)}
                  {e.text && <code className="block opacity-80">{e.text}</code>}
                </li>
              ))}
            </ul>
          )}
          {(trial.undefined_citations ?? 0) > 0 && <p>{t('papers.template.citations', { count: trial.undefined_citations! })}</p>}
          {(trial.sample_text ?? []).length > 0 && <p>{t('papers.template.sample_text', { items: joined(tr, trial.sample_text!) })}</p>}
          {trial.no_end && <p>{t('papers.template.no_end')}</p>}
          <p>{t('papers.template.until')}</p>
          <p className="break-words">{t(report.supported ? 'papers.template.repair' : 'papers.template.unsupported', { path: report.main })}</p>
          <div className="flex flex-wrap gap-2">
            {report.supported && copy}
            <button
              type="button"
              className="btn btn-sm"
              disabled={readOnly || tryAgain.isPending}
              title={readOnly ? hint : undefined}
              aria-busy={tryAgain.isPending}
              onClick={() => tryAgain.mutate(id)}
            >
              {t(tryAgain.isPending ? 'web.templates.trying' : 'web.templates.try_again')}
            </button>
          </div>
          {tryAgain.isError && (
            <p role="alert" className={`rounded border px-2 py-1 ${TONE_CLASSES.danger}`}>
              {errorText(tryAgain.error)}
            </p>
          )}
        </>
      )}
      {(trial.found ?? []).length > 0 && <p>{t('papers.template.found', { items: parts(trial.found) })}</p>}
      {(trial.missing ?? []).length > 0 && <p>{t('papers.template.missing', { items: parts(trial.missing) })}</p>}
      {report.notes.length > 0 && (
        <div>
          <p className="font-medium">{t('papers.template.look_at')}</p>
          <ul className="list-disc pl-5">
            {report.notes.map((n) => (
              <li key={n.code} className="break-words">
                {noteText(tr, n)}
              </li>
            ))}
          </ul>
          {ready && report.notes.some((n) => n.code === 'switches') && copy}
        </div>
      )}
      {unused.length > 0 && (
        <details className="text-xs">
          <summary className="cursor-pointer">{t('papers.template.not_taken')}</summary>
          <ul className="list-disc pl-5">
            {unused.map((g) => (
              <li key={g.why} className="break-words">
                {t(`papers.template.unused.${g.why}`, { items: joined(tr, g.files, g.count, Math.min(g.files.length, 8)) })}
              </li>
            ))}
          </ul>
        </details>
      )}
      {report.licence && <p className="muted break-words text-xs">{t('papers.template.licence', { text: report.licence })}</p>}
    </div>
  );
}

/**
 * Add the files a publisher offers and build a sample with them. `venue`: whose official template it is, as proposed;
 * `paper`: opened from it, so the template can be used for it at once.
 */
export function AddTemplateDialog({ ws, venue: proposed = '', paper, onClose }: { ws: string; venue?: string; paper?: PaperDetail; onClose: () => void }) {
  const { t } = useT();
  const venues = useVenues(ws);
  const { add } = useChangeTemplates(ws);
  const errorText = useErrorText();
  const toast = useToast();
  const format = useSetPaperFormat(ws, paper?.id ?? '');
  const build = useBuildPaper(ws, paper?.id ?? '');
  const [source, setSource] = useState<TemplateSource | null>(null);
  const [problem, setProblem] = useState<TemplateProblem | null>(null);
  const [venue, setVenue] = useState(proposed);
  const [title, setTitle] = useState('');
  const [samples, setSamples] = useState<PaperTemplateSample[]>([]);
  const [sample, setSample] = useState<string | null>(null);
  const reading = useRef(0);
  const ids = { zip: useId(), folder: useId(), venue: useId(), title: useId(), form: useId() };
  const added = add.data?.template.id ?? null;
  const found = usePaperTemplate(ws, added);
  const ready = found.data?.template.state === 'ready' && (!paper || found.data.template.languages.includes(paper.paper_language));
  const using = format.isPending || build.isPending;
  const profiles = venues.data?.profiles ?? [];
  const mine = isApiError(add.error) && add.error.code === 'papers.template_exists' && add.error.details.layer === 'user';
  const choosing = isApiError(add.error) && add.error.code === 'papers.template_choose_sample';

  const pick = async (read: Promise<TemplateSource | TemplateProblem> | null) => {
    const turn = ++reading.current;
    setSource(null);
    setProblem(null);
    setSamples([]);
    setSample(null);
    add.reset();
    const got = await read;
    if (turn !== reading.current || !got) return;
    if ('code' in got) setProblem(got);
    else setSource(got);
  };

  const send = (replace = false) => {
    if (!source) return;
    add.mutate(
      { ...source, venue: venue || null, title: title.trim() || null, sample, ...(replace ? { replace } : {}) },
      {
        onError: (error) => {
          if (!isApiError(error) || error.code !== 'papers.template_choose_sample') return;
          const candidates = error.details.candidates as PaperTemplateSample[];
          setSamples(candidates);
          setSample(candidates.find((x) => x.proposed)?.file ?? null);
        },
      },
    );
  };

  const use = async () => {
    if (!paper || !added) return;
    try {
      if (paper.template !== added) await format.mutateAsync({ changes: { template: added, toml_sha256: paper.toml_file_sha256 } });
      const result = await build.mutateAsync();
      toast.push({ kind: result.ok ? 'success' : 'error', message: t(result.ok ? 'web.templates.built' : 'web.templates.not_built', { id: paper.id }) });
      onClose();
    } catch {
      // the message below says why
    }
  };

  if (added) {
    const failed = format.error ?? build.error;
    return (
      <Dialog
        open
        wide
        onClose={onClose}
        title={add.data!.template.name}
        footer={
          <>
            <button type="button" className="btn" onClick={onClose}>
              {t('common.close')}
            </button>
            {paper && ready && (
              <button type="button" className="btn btn-primary" disabled={using} aria-busy={using} onClick={() => void use()}>
                {using ? t('web.paper.build.building') : t('web.templates.use', { id: paper.id })}
              </button>
            )}
          </>
        }
      >
        <TemplateReport ws={ws} id={added} />
        {failed && (
          <p role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
            {errorText(failed)}
          </p>
        )}
      </Dialog>
    );
  }

  const usable = samples.filter((x) => x.usable);
  const others = samples.filter((x) => !x.usable);
  const line = (x: PaperTemplateSample) =>
    [`${x.class}${x.options ? `[${x.options}]` : ''}`, x.bibliography && t('web.templates.reference_style', { style: x.bibliography }), x.anonymous ? t('papers.template.anonymous') : ''].filter(Boolean).join(' · ');
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.templates.add_title')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form={ids.form} className="btn btn-primary" disabled={!source || add.isPending || (samples.length > 0 && !sample)} aria-busy={add.isPending}>
            {t('web.templates.submit')}
          </button>
        </>
      }
    >
      <form
        id={ids.form}
        onSubmit={(e: FormEvent) => {
          e.preventDefault();
          send();
        }}
      >
        <Field label={t('web.templates.zip')} htmlFor={ids.zip}>
          <input
            id={ids.zip}
            type="file"
            className="input"
            disabled={add.isPending}
            onChange={(e) => void pick(e.target.files?.[0] ? readTemplateZip(e.target.files[0]) : null)}
          />
        </Field>
        <Field label={t('web.templates.folder')} htmlFor={ids.folder} hint={t('web.templates.folder_hint')}>
          <input
            id={ids.folder}
            type="file"
            className="input"
            disabled={add.isPending}
            ref={(node) => node?.setAttribute('webkitdirectory', '')}
            onChange={(e) => void pick(e.target.files?.length ? readTemplateFolder([...e.target.files]) : null)}
          />
        </Field>
        {source && (
          <p className="mb-3 break-words text-sm" data-testid="template-source">
            {t('web.templates.chosen', { name: source.name })}
          </p>
        )}
        {problem && (
          <p role="alert" className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
            {t(`errors.papers.${problem.code}`, problem.values)}
          </p>
        )}
        <Field label={t('web.templates.venue')} htmlFor={ids.venue} hint={<VenueNotListed ws={ws} />}>
          <select id={ids.venue} className="input" value={venue} onChange={(e) => setVenue(e.target.value)}>
            <option value="">{t('web.paper.new.venue_none')}</option>
            {venue && !profiles.some((p) => p.id === venue) && <option value={venue}>{venue}</option>}
            {profiles.map((p) => (
              <option key={p.id} value={p.id}>
                {p.name}
              </option>
            ))}
          </select>
        </Field>
        <Field label={t('web.templates.name')} htmlFor={ids.title} hint={t('web.templates.name_hint')}>
          <input id={ids.title} className="input" maxLength={80} value={title} onChange={(e) => setTitle(e.target.value)} />
        </Field>
        {samples.length > 0 && (
          <fieldset className="mb-3">
            <legend className="label">{t('papers.template.samples')}</legend>
            <ul className="orange-scrollbar grid max-h-48 gap-1 overflow-y-auto text-sm">
              {usable.map((x) => (
                <li key={x.file}>
                  <label className="inline-flex min-w-0 items-start gap-2">
                    <input type="radio" name={`${ids.form}-sample`} className="mt-1" checked={sample === x.file} onChange={() => setSample(x.file)} />
                    <span className="min-w-0 break-words">
                      <span className="font-mono text-xs">{x.file}</span>
                      <span className="muted block text-xs">{line(x)}</span>
                    </span>
                  </label>
                </li>
              ))}
            </ul>
            {others.length > 0 && (
              <details className="muted mt-1 text-xs">
                <summary className="cursor-pointer">{t('web.templates.unusable', { count: others.length })}</summary>
                <ul className="list-disc pl-5">
                  {others.map((x) => (
                    <li key={x.file} className="break-words">
                      {x.file}: {t('papers.template.unusable', { reason: x.reason })}
                    </li>
                  ))}
                </ul>
              </details>
            )}
          </fieldset>
        )}
        <p className="muted text-xs">
          {t('papers.template.owner')}
          <br />
          {t('web.templates.terms')}
        </p>
        {add.isPending && (
          <p role="status" className="mt-3 text-sm">
            {t('web.templates.trying')}
          </p>
        )}
        {add.isError && !choosing && (
          <div role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
            <p>{errorText(add.error)}</p>
            {mine && (
              <button type="button" className="btn btn-sm mt-2" onClick={() => send(true)}>
                {t('web.templates.replace', { name: String(isApiError(add.error) ? add.error.details.name : '') })}
              </button>
            )}
          </div>
        )}
      </form>
    </Dialog>
  );
}
