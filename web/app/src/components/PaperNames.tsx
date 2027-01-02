import { useId, useState, type FormEvent } from 'react';
import type { AcceptPaperFormatRequest, PaperAuthorNames, PaperDetail, PaperNamePlace } from '@orange/sdk';
import { useAcceptPaperFormat } from '../api/hooks';
import { useT } from '../i18n/useT';
import { joined, placeText, where } from '../lib/paperText';
import { useToast } from './Toasts';
import { Dialog, Field, TONE_CLASSES, useErrorText } from './ui';

const SHOWN = 5;

/** Whether the PDF prints the authors, and why (WRITING.md §6c): always there, so that no setting is forgotten. */
export function NamesLine({ names }: { names: PaperAuthorNames }) {
  const tr = useT();
  const { t } = tr;
  const wrong = names.case === 'printed_blind' && !names.accepted;
  const line = t(`papers.names.${names.case}`, { venue: names.venue ?? '' });
  return (
    <div className="grid min-w-0 grid-cols-1 gap-1" data-testid="author-names">
      <p className={wrong ? 'font-semibold text-red-700 dark:text-red-300' : undefined}>{names.accepted ? t('papers.names.accepted', { text: line }) : line}</p>
      {names.switches && names.switches.length > 0 && <p className="break-words text-xs">{t('papers.names.switches', { items: joined(tr, names.switches) })}</p>}
      {names.main && (
        <p className="flex min-w-0 flex-wrap items-center gap-2 text-xs">
          <span className="break-all font-mono">{names.main}</span>
          <button type="button" className="btn btn-sm" onClick={() => void navigator.clipboard?.writeText(names.main ?? '')}>
            {t('web.templates.copy_path')}
          </button>
        </p>
      )}
      {names.outdated && <p className={`rounded border px-2 py-1 text-xs ${TONE_CLASSES.warning}`}>{t('papers.names.outdated')}</p>}
      {names.acknowledgements_left_out && <p className="muted text-xs">{t('papers.names.acknowledgements')}</p>}
    </div>
  );
}

function Place({ place }: { place: PaperNamePlace }) {
  const tr = useT();
  const tone = place.blocking && !place.accepted ? TONE_CLASSES.danger : place.accepted ? TONE_CLASSES.neutral : TONE_CLASSES.warning;
  return (
    <li className={`min-w-0 break-words rounded border px-2 py-1 ${tone}`}>
      {placeText(tr, place)}
      {place.words && <span className="block">{tr.t('papers.names.words', { words: place.words })}</span>}
      {place.file && <span className="block font-mono opacity-80">{where(place)}</span>}
    </li>
  );
}

/** Where the paper still shows who the authors are, or may do so; what blocks comes first and is never folded away. */
export function PlaceList({ places, more }: { places: PaperNamePlace[]; more: number }) {
  const { t } = useT();
  const [all, setAll] = useState(false);
  const open = places.filter((p) => p.blocking && !p.accepted).length;
  const shown = all ? places : places.slice(0, Math.max(SHOWN, open));
  if (places.length === 0) return null;
  return (
    <>
      <ul className="grid gap-1 text-xs" aria-label={t('web.paper.gates.accept_not_anonymous')}>
        {shown.map((place) => (
          <Place key={place.hash} place={place} />
        ))}
      </ul>
      {shown.length < places.length && (
        <div>
          <button type="button" className="btn btn-sm btn-ghost" onClick={() => setAll(true)}>
            {t('web.paper.format.show_more', { count: places.length - shown.length })}
          </button>
        </div>
      )}
      {more > 0 && shown.length === places.length && <p className="muted text-xs">{t('papers.names.more_places', { count: more })}</p>}
    </>
  );
}

/** Accept one gate about the author names, with a reason; the places are those of the paper that is shown. */
export function AcceptFormatDialog({ ws, paper, gate, onClose }: { ws: string; paper: PaperDetail; gate: AcceptPaperFormatRequest['gate']; onClose: () => void }) {
  const { t } = useT();
  const accept = useAcceptPaperFormat(ws, paper.id);
  const toast = useToast();
  const errorText = useErrorText();
  const [reason, setReason] = useState('');
  const id = useId();
  const places = gate === 'not_anonymous' ? (paper.format?.places ?? []).filter((p) => p.blocking && !p.accepted) : [];
  // what blocks comes first: after a hint there are only hints
  const more = (paper.format?.places ?? []).every((p) => p.blocking) ? (paper.format?.more_places ?? 0) : 0;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!reason.trim()) return;
    accept.mutate(
      { gate, reason: reason.trim(), revision: paper.revision },
      {
        onSuccess: () => {
          toast.push({ kind: 'success', message: t('web.paper.gates.accept_done') });
          onClose();
        },
      },
    );
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t(`web.paper.gates.accept_${gate}`)}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form={`${id}-form`} className="btn btn-primary" disabled={!reason.trim() || accept.isPending} aria-busy={accept.isPending}>
            {t('web.paper.review.accept')}
          </button>
        </>
      }
    >
      <form id={`${id}-form`} onSubmit={submit}>
        <p className="mb-3 text-sm">{t(`web.paper.gates.accept_${gate}_intro`, { venue: paper.author_names?.venue ?? '', count: places.length, more })}</p>
        {places.length > 0 && (
          <ul className="mb-3 grid max-h-60 gap-1 overflow-y-auto text-xs" aria-label={t('web.paper.gates.accept_not_anonymous')}>
            {places.map((place) => (
              <Place key={place.hash} place={place} />
            ))}
          </ul>
        )}
        <Field label={t('web.paper.review.reason')} htmlFor={id}>
          <textarea id={id} className="input min-h-16" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={2000} required />
        </Field>
        {accept.isError && (
          <p role="alert" className={`mt-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
            {errorText(accept.error)}
          </p>
        )}
      </form>
    </Dialog>
  );
}
