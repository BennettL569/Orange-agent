import { useId, useState, type FormEvent } from 'react';
import { useParams } from 'react-router';
import { isApiError, type ReferenceEntry, type ReferenceIssue, type ReferenceStatusFilter } from '@orange/sdk';
import {
  useAddReference,
  useCheckRetractions,
  useConfirmReference,
  useFetchFulltext,
  usePoints,
  useReferenceText,
  useReferences,
  useReferencesFromPoints,
  useRemoveReference,
  useVerifyReferences,
} from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { ImportReferencesDialog } from '../components/ImportReferencesDialog';
import { FromPointsResult, RetractionSummary, VerifyReferences, formatBibLocator } from '../components/ReferenceParts';
import { useToast } from '../components/Toasts';
import { Badge, Dialog, EmptyState, ErrorState, Field, Loading, PageHeader, Section, TONE_CLASSES, detailValues, useErrorText } from '../components/ui';
import { useT } from '../i18n/useT';
import { safeHttpUrl } from '../lib/safeUrl';
import { usePageTitle } from '../lib/usePageTitle';

type Candidate = { key: string; title: string; year?: number | null; authors: string[] };

/** A verification issue in words (`literature.issue.<code>` with its details), the code if there is no text. */
function useIssueText(): (issue: ReferenceIssue) => string {
  const { tryT } = useT();
  return (issue) => tryT(`literature.issue.${issue.code}`, detailValues(issue.details)) ?? issue.code;
}

/**
 * The project's reference library (`references/library.json`; docs/dev/REFERENCES.md): add known works with
 * verification, bring in the works research points name, confirm by hand, re-check retractions, fetch and
 * read open-access full texts. Full texts are third-party text: shown as plain text only, never rendered.
 */
export function ReferencesPage() {
  const { ws = '' } = useParams();
  const { t } = useT();
  const [status, setStatus] = useState<ReferenceStatusFilter>('all');
  const [importOpen, setImportOpen] = useState(false);
  const refs = useReferences(ws, status);
  const { readOnly, hint } = useReadOnly(ws);
  usePageTitle(t('web.references.title'), ws);
  const counts = refs.data?.counts;
  const unverifiedKeys =
    status === 'unverified'
      ? (refs.data?.items ?? []).filter((e) => !e.verified && e.retracted !== true).map((e) => e.citekey)
      : [];

  return (
    <>
      <PageHeader title={t('web.references.title')} subtitle={t('web.references.subtitle')} actions={<RetractionCheck ws={ws} />} />
      <div className="grid gap-5">
        <div className="card p-4 text-sm leading-relaxed sm:p-5" data-testid="references-intro">
          <p>{t('web.references.intro')}</p>
          <p className="muted mt-2 text-xs">{t('web.references.fulltext_note')}</p>
        </div>
        <div className="grid gap-5 lg:grid-cols-2">
          <AddReferenceForm ws={ws} />
          <FromPointsForm ws={ws} />
        </div>
        <Section
          title={t('web.references.library')}
          id="references-library"
          actions={
            <div className="flex flex-wrap items-center gap-3">
              <button
                type="button"
                className="btn btn-sm"
                disabled={readOnly}
                title={readOnly ? hint : undefined}
                onClick={() => setImportOpen(true)}
              >
                {t('web.ref_import.open')}
              </button>
              <label className="inline-flex items-center gap-2 text-sm">
                <span className="whitespace-nowrap">{t('web.references.filter')}</span>
                <select className="input w-auto py-1" value={status} onChange={(e) => setStatus(e.target.value as ReferenceStatusFilter)}>
                  {(['all', 'citable', 'unverified', 'retracted'] as const).map((s) => (
                    <option key={s} value={s}>
                      {t(`web.references.filter.${s}`)}
                    </option>
                  ))}
                </select>
              </label>
            </div>
          }
        >
          {counts && <p className="muted mb-3 text-xs" data-testid="references-counts">{t('web.references.counts', { ...counts })}</p>}
          {status === 'unverified' && (
            <VerifyReferences ws={ws} citekeys={unverifiedKeys} offlineReason={refs.data?.offline_reason} className="mb-3" />
          )}
          {refs.isPending ? (
            <Loading />
          ) : refs.isError ? (
            <ErrorState error={refs.error} onRetry={() => void refs.refetch()} />
          ) : refs.data.items.length === 0 ? (
            <EmptyState>{t('web.references.empty')}</EmptyState>
          ) : (
            <ul className="grid gap-3">
              {refs.data.items.map((entry) => (
                <ReferenceRow key={entry.citekey} ws={ws} entry={entry} />
              ))}
            </ul>
          )}
        </Section>
      </div>
      {importOpen && (
        <ImportReferencesDialog ws={ws} offlineReason={refs.data?.offline_reason} onClose={() => setImportOpen(false)} />
      )}
    </>
  );
}

// -- add a known work --------------------------------------------------------------------------

function AddReferenceForm({ ws }: { ws: string }) {
  const { t } = useT();
  const add = useAddReference(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const issueText = useIssueText();
  const id = useId();
  const [text, setText] = useState('');
  const [authors, setAuthors] = useState('');
  const [year, setYear] = useState('');
  const [citekey, setCitekey] = useState('');
  const [keep, setKeep] = useState(false);

  const refused = add.error && isApiError(add.error) && add.error.code === 'references.not_verified' ? add.error.details : null;
  const issues = (refused?.issue_details as ReferenceIssue[] | undefined) ?? [];
  const candidates = (refused?.candidates as Candidate[] | undefined) ?? [];

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (readOnly) return;
    const names = authors
      .split(/[\n,;]/)
      .map((a) => a.trim())
      .filter(Boolean);
    const y = Number.parseInt(year, 10);
    add.mutate(
      {
        text: text.trim(),
        ...(names.length > 0 ? { authors: names } : {}),
        ...(Number.isFinite(y) ? { year: y } : {}),
        ...(citekey.trim() ? { citekey: citekey.trim() } : {}),
        ...(keep ? { allow_unverified: true } : {}),
      },
      {
        onSuccess: (res) => {
          toast.push({
            kind: 'success',
            message: res.created
              ? res.entry.citable
                ? t('web.references.add.added', { citekey: res.entry.citekey })
                : t('web.references.add.added_unverified', { citekey: res.entry.citekey })
              : t('web.references.add.already', { citekey: res.entry.citekey }),
          });
          setText('');
          setAuthors('');
          setYear('');
          setCitekey('');
          setKeep(false);
        },
      },
    );
  };

  return (
    <Section title={t('web.references.add.title')} id="references-add">
      <form onSubmit={submit} aria-label={t('web.references.add.title')}>
        <Field label={t('web.references.add.text')} hint={t('web.references.add.text_hint')} htmlFor={`${id}-text`}>
          <input id={`${id}-text`} className="input w-full" value={text} onChange={(e) => setText(e.target.value)} maxLength={1000} />
        </Field>
        <div className="grid gap-x-3 sm:grid-cols-[1fr_7rem]">
          <Field label={t('web.references.add.authors')} htmlFor={`${id}-authors`}>
            <input id={`${id}-authors`} className="input w-full" value={authors} onChange={(e) => setAuthors(e.target.value)} />
          </Field>
          <Field label={t('web.references.add.year')} htmlFor={`${id}-year`}>
            <input id={`${id}-year`} className="input w-full" inputMode="numeric" value={year} onChange={(e) => setYear(e.target.value.replace(/\D/g, '').slice(0, 4))} />
          </Field>
        </div>
        <Field label={t('web.references.add.citekey')} hint={t('web.references.add.citekey_hint')} htmlFor={`${id}-citekey`}>
          <input id={`${id}-citekey`} className="input w-full font-mono" value={citekey} onChange={(e) => setCitekey(e.target.value)} maxLength={200} />
        </Field>
        <label className="mb-3 flex items-start gap-2 text-sm">
          <input type="checkbox" className="mt-1" checked={keep} onChange={(e) => setKeep(e.target.checked)} />
          <span>{t('web.references.add.keep')}</span>
        </label>
        <button type="submit" className="btn btn-primary" disabled={!text.trim() || add.isPending || readOnly} title={readOnly ? hint : undefined} aria-busy={add.isPending}>
          {add.isPending ? t('web.references.add.checking') : t('web.references.add.submit')}
        </button>
      </form>
      {add.isError && (
        <div role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`} data-testid="add-reference-error">
          <p>{errorText(add.error)}</p>
          {issues.length > 0 && (
            <ul className="mt-2 list-disc break-words pl-5 text-xs">
              {issues.map((issue, i) => (
                <li key={`${issue.code}-${i}`}>{issueText(issue)}</li>
              ))}
            </ul>
          )}
          {candidates.length > 0 && (
            <>
              <p className="mt-2 text-xs font-medium">{t('web.references.add.candidates')}</p>
              <ul className="mt-1 grid gap-1 text-xs">
                {candidates.map((c) => (
                  <li key={c.key} className="min-w-0 break-words [overflow-wrap:anywhere]">
                    <span className="font-medium">{c.title}</span> {[c.authors.slice(0, 3).join(', '), c.year].filter(Boolean).join(' · ')}{' '}
                    <span className="font-mono">{c.key}</span>
                  </li>
                ))}
              </ul>
            </>
          )}
          {refused && <p className="mt-2 text-xs">{t('web.references.add.keep_hint')}</p>}
        </div>
      )}
    </Section>
  );
}

// -- the works research points name ---------------------------------------------------------

function FromPointsForm({ ws }: { ws: string }) {
  const { t } = useT();
  const points = usePoints(ws);
  const run = useReferencesFromPoints(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  const [chosen, setChosen] = useState<string[]>([]);
  const toggle = (pid: string) => setChosen((c) => (c.includes(pid) ? c.filter((x) => x !== pid) : [...c, pid]));
  const items = points.data ?? [];
  return (
    <Section title={t('web.references.points.title')} id="references-points">
      <p className="mb-3 text-xs leading-relaxed">{t('web.references.points.intro')}</p>
      {points.isPending ? (
        <Loading />
      ) : points.isError ? (
        <ErrorState error={points.error} onRetry={() => void points.refetch()} />
      ) : items.length === 0 ? (
        <EmptyState>{t('web.references.points.none')}</EmptyState>
      ) : (
        <fieldset className="mb-3 max-h-56 overflow-y-auto rounded-md border border-stone-200 p-2 dark:border-stone-700">
          <legend className="sr-only">{t('web.references.points.choose')}</legend>
          {items.map((p) => (
            <label key={p.id} className="flex items-start gap-2 py-0.5 text-sm">
              <input type="checkbox" className="mt-1" checked={chosen.includes(p.id)} onChange={() => toggle(p.id)} />
              <span>
                <span className="font-mono text-xs">{p.id}</span> {p.title}
              </span>
            </label>
          ))}
        </fieldset>
      )}
      <button
        type="button"
        className="btn"
        disabled={chosen.length === 0 || run.isPending || readOnly}
        title={readOnly ? hint : undefined}
        aria-busy={run.isPending}
        onClick={() => run.mutate(chosen.slice(0, 20))}
      >
        {run.isPending ? t('web.references.points.running') : t('web.references.points.run', { count: chosen.length })}
      </button>
      {run.isError && (
        <p role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
          {errorText(run.error)}
        </p>
      )}
      {run.data && <FromPointsResult items={run.data} />}
    </Section>
  );
}

// -- retraction re-check -------------------------------------------------------------------

function RetractionCheck({ ws }: { ws: string }) {
  const { t } = useT();
  const check = useCheckRetractions(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  const [force, setForce] = useState(false);
  return (
    <div className="flex max-w-xl flex-col items-end gap-2">
      <div className="flex flex-wrap items-center gap-3">
        <label className="inline-flex items-center gap-2 text-sm">
          <input type="checkbox" checked={force} onChange={(e) => setForce(e.target.checked)} />
          {t('web.references.retractions.force')}
        </label>
        <button type="button" className="btn" disabled={check.isPending || readOnly} title={readOnly ? hint : undefined} aria-busy={check.isPending} onClick={() => check.mutate(force ? { force: true } : {})}>
          {check.isPending ? t('web.references.retractions.running') : t('web.references.retractions.run')}
        </button>
      </div>
      {check.isError && (
        <p role="alert" className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
          {errorText(check.error)}
        </p>
      )}
      {check.data && <RetractionSummary report={check.data} />}
    </div>
  );
}

// -- one library entry ---------------------------------------------------------------------

function StatusBadges({ entry }: { entry: ReferenceEntry }) {
  const { t } = useT();
  const unknown = entry.retraction?.status === 'unknown' || entry.issues.some((i) => i.code === 'retraction_unchecked' && !i.blocking);
  return (
    <>
      {entry.status === 'retracted' ? (
        <Badge tone="danger">{t('web.references.status.retracted')}</Badge>
      ) : entry.status === 'verified' ? (
        <Badge tone="success">{t('web.references.status.verified')}</Badge>
      ) : (
        <Badge tone="warning">{t('web.references.status.unverified')}</Badge>
      )}
      {entry.concern && <Badge tone="warning">{t('web.references.status.concern')}</Badge>}
      {unknown && entry.status !== 'retracted' && <Badge>{t('web.references.status.retraction_unknown')}</Badge>}
      {entry.citable && entry.retraction_checkable && !entry.retraction_fresh && (
        <Badge tone="warning">{t('web.references.status.retraction_due')}</Badge>
      )}
      {entry.fulltext_available && <Badge tone="teal">{t('web.references.status.fulltext')}</Badge>}
    </>
  );
}

function ReferenceRow({ ws, entry }: { ws: string; entry: ReferenceEntry }) {
  const { t, tryT, formatDate } = useT();
  const toast = useToast();
  const errorText = useErrorText();
  const issueText = useIssueText();
  const fetch = useFetchFulltext(ws);
  const verify = useVerifyReferences(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const [dialog, setDialog] = useState<'confirm' | 'remove' | 'read' | null>(null);
  const href = entry.doi
    ? safeHttpUrl(`https://doi.org/${entry.doi}`)
    : entry.arxiv
      ? safeHttpUrl(`https://arxiv.org/abs/${entry.arxiv}`)
      : entry.pmid
        ? safeHttpUrl(`https://pubmed.ncbi.nlm.nih.gov/${encodeURIComponent(entry.pmid)}/`)
        : entry.openreview
          ? safeHttpUrl(`https://openreview.net/forum?id=${encodeURIComponent(entry.openreview)}`)
          : null;
  const canConfirm = !entry.verified && entry.retracted !== true;
  // Orange does not fetch the full text of a retracted work (a text fetched earlier stays readable)
  const canFetch = entry.retracted !== true;
  const checked = entry.retraction_checked_at;
  const authorText =
    entry.authors.length > 0
      ? entry.authors_incomplete
        ? t('web.ref_import.authors_et_al', { authors: entry.authors.slice(0, 6).join(', ') })
        : entry.authors.slice(0, 6).join(', ')
      : '';
  const locator = formatBibLocator(entry.volume, entry.issue, entry.pages);

  const runVerify = () => {
    if (readOnly) return;
    verify.mutate([entry.citekey], {
      onSuccess: (res) => {
        const item = res.items[0];
        if (!item) return;
        if (item.outcome === 'verified') {
          toast.push({ kind: 'success', message: t('web.ref_import.verify.row_verified', { citekey: entry.citekey }) });
        } else {
          const outcome =
            item.outcome === 'not_verified'
              ? t('web.ref_import.verify.outcome_not_verified')
              : (tryT(`references.verify.outcome.${item.outcome}`) ?? item.outcome);
          toast.push({ kind: 'error', message: t('web.ref_import.verify.row_failed', { citekey: entry.citekey, outcome }) });
        }
      },
      onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
    });
  };

  const runFetch = (refresh: boolean) => {
    if (readOnly) return;
    fetch.mutate(
      { citekey: entry.citekey, body: refresh ? { refresh: true } : {} },
      {
        onSuccess: (res) =>
          toast.push({
            kind: 'success',
            message: t('web.references.fulltext.fetched', {
              citekey: entry.citekey,
              origin: t(`web.references.origin.${res.fulltext.origin}`),
            }),
          }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };

  return (
    <li className="min-w-0 rounded-md border border-stone-200 px-3 py-2 text-sm dark:border-stone-700" data-testid={`reference-${entry.citekey}`}>
      <div className="flex flex-wrap items-center gap-2">
        <span className="min-w-0 break-all font-mono text-xs">{entry.citekey}</span>
        <StatusBadges entry={entry} />
      </div>
      <p className="mt-1 break-words font-medium">
        {href ? (
          <a href={href} target="_blank" rel="noopener noreferrer">
            {entry.title}
          </a>
        ) : (
          entry.title
        )}
      </p>
      <p className="muted break-words text-xs">{[authorText, entry.venue, entry.year, locator].filter(Boolean).join(' · ')}</p>
      <p className="muted mt-1 break-words text-xs">
        {[
          entry.method ? t('web.references.method_line', { method: tryT(`web.references.method.${entry.method}`) ?? entry.method }) : null,
          entry.note ? t('web.references.note', { note: entry.note }) : null,
          entry.retraction_checkable
            ? checked
              ? t('web.references.retraction_checked', { time: formatDate(checked) })
              : t('web.references.retraction_never')
            : t('web.references.retraction_no_doi'),
        ]
          .filter(Boolean)
          .join(' · ')}
      </p>
      {entry.issues.filter((i) => i.blocking || i.code === 'expression_of_concern').length > 0 && (
        <ul className="mt-1 list-disc break-words pl-5 text-xs">
          {entry.issues
            .filter((i) => i.blocking || i.code === 'expression_of_concern')
            .map((issue, i) => (
              <li key={`${issue.code}-${i}`}>{issueText(issue)}</li>
            ))}
        </ul>
      )}
      <div className="mt-2 flex flex-wrap gap-2">
        {canConfirm && (
          <>
            <button
              type="button"
              className="btn btn-sm"
              disabled={verify.isPending || readOnly}
              title={readOnly ? hint : undefined}
              aria-busy={verify.isPending}
              aria-label={t('web.ref_import.verify.row_aria', { citekey: entry.citekey })}
              onClick={runVerify}
            >
              {verify.isPending ? t('web.ref_import.verify.running') : t('web.ref_import.verify.row_button')}
            </button>
            <button type="button" className="btn btn-sm" onClick={() => setDialog('confirm')} disabled={readOnly} title={readOnly ? hint : undefined}>
              {t('web.references.confirm.button')}
            </button>
          </>
        )}
        {canFetch && (
          <button
            type="button"
            className="btn btn-sm"
            disabled={fetch.isPending || readOnly}
            title={readOnly ? hint : undefined}
            aria-busy={fetch.isPending}
            onClick={() => runFetch(entry.fulltext_available)}
            aria-label={t(entry.fulltext_available ? 'web.references.fulltext.refetch_aria' : 'web.references.fulltext.fetch_aria', { citekey: entry.citekey })}
          >
            {fetch.isPending
              ? t('web.references.fulltext.fetching')
              : entry.fulltext_available
                ? t('web.references.fulltext.refetch')
                : t('web.references.fulltext.fetch')}
          </button>
        )}
        {entry.fulltext_available && (
          <button
            type="button"
            className="btn btn-sm"
            onClick={() => setDialog('read')}
            aria-label={t('web.references.fulltext.read_aria', { citekey: entry.citekey })}
          >
            {t('web.references.fulltext.read')}
          </button>
        )}
        <button
          type="button"
          className="btn btn-sm btn-ghost ml-auto"
          onClick={() => setDialog('remove')}
          disabled={readOnly}
          title={readOnly ? hint : undefined}
          aria-label={t('web.references.remove.aria', { citekey: entry.citekey })}
        >
          {t('web.references.remove.button')}
        </button>
      </div>
      {dialog === 'confirm' && <ConfirmDialog ws={ws} entry={entry} onClose={() => setDialog(null)} />}
      {dialog === 'remove' && <RemoveDialog ws={ws} entry={entry} onClose={() => setDialog(null)} />}
      {dialog === 'read' && <ReaderDialog ws={ws} entry={entry} onClose={() => setDialog(null)} />}
    </li>
  );
}

function ConfirmDialog({ ws, entry, onClose }: { ws: string; entry: ReferenceEntry; onClose: () => void }) {
  const { t } = useT();
  const confirm = useConfirmReference(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  const toast = useToast();
  const id = useId();
  const [note, setNote] = useState('');
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (readOnly) return;
    confirm.mutate(
      { citekey: entry.citekey, note: note.trim(), revision: entry.revision },
      {
        onSuccess: () => {
          toast.push({ kind: 'success', message: t('web.references.confirm.done', { citekey: entry.citekey }) });
          onClose();
        },
      },
    );
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.references.confirm.title', { citekey: entry.citekey })}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form={`${id}-form`} className="btn btn-primary" disabled={!note.trim() || confirm.isPending || readOnly} title={readOnly ? hint : undefined} aria-busy={confirm.isPending}>
            {t('web.references.confirm.submit')}
          </button>
        </>
      }
    >
      <form id={`${id}-form`} onSubmit={submit}>
        <p className="mb-3 break-words text-sm">{t('web.references.confirm.intro', { title: entry.title })}</p>
        <Field label={t('web.references.confirm.note')} hint={t('web.references.confirm.note_hint')} htmlFor={`${id}-note`}>
          <textarea id={`${id}-note`} className="input w-full" rows={3} maxLength={500} value={note} onChange={(e) => setNote(e.target.value)} />
        </Field>
        {confirm.isError && (
          <p role="alert" className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
            {errorText(confirm.error)}
          </p>
        )}
      </form>
    </Dialog>
  );
}

function RemoveDialog({ ws, entry, onClose }: { ws: string; entry: ReferenceEntry; onClose: () => void }) {
  const { t } = useT();
  const remove = useRemoveReference(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  const toast = useToast();
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.references.remove.title', { citekey: entry.citekey })}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button
            type="button"
            className="btn btn-danger"
            disabled={remove.isPending || readOnly}
            title={readOnly ? hint : undefined}
            aria-busy={remove.isPending}
            onClick={() =>
              remove.mutate(
                { citekey: entry.citekey, revision: entry.revision },
                {
                  onSuccess: () => {
                    toast.push({ kind: 'success', message: t('web.references.remove.done', { citekey: entry.citekey }) });
                    onClose();
                  },
                },
              )
            }
          >
            {t('web.references.remove.submit')}
          </button>
        </>
      }
    >
      <p className="break-words text-sm">{t('web.references.remove.intro', { title: entry.title })}</p>
      {remove.isError && (
        <p role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
          {errorText(remove.error)}
        </p>
      )}
    </Dialog>
  );
}

/** The parsed full text as plain text: third-party content is never rendered as HTML or Markdown. */
function ReaderDialog({ ws, entry, onClose }: { ws: string; entry: ReferenceEntry; onClose: () => void }) {
  const { t } = useT();
  const text = useReferenceText(ws, entry.citekey);
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.references.reader.title', { citekey: entry.citekey })}
      footer={
        <button type="button" className="btn" onClick={onClose}>
          {t('common.close')}
        </button>
      }
    >
      <p className="muted mb-2 text-xs">{t('web.references.reader.note')}</p>
      {text.isPending ? (
        <Loading />
      ) : text.isError ? (
        <ErrorState error={text.error} onRetry={() => void text.refetch()} />
      ) : (
        <>
          <pre className="max-h-[60vh] overflow-auto rounded-md bg-stone-50 p-3 text-xs whitespace-pre-wrap dark:bg-stone-900" data-testid="fulltext-text">
            {text.data.text}
          </pre>
          {text.data.truncated && <p className="muted mt-2 text-xs">{t('web.references.reader.truncated', { path: text.data.path })}</p>}
          <p className="muted mt-2 break-all font-mono text-xs">{text.data.path}</p>
        </>
      )}
    </Dialog>
  );
}
