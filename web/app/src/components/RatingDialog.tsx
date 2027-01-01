import { useEffect, useId, useRef, useState, type Dispatch, type FormEvent, type KeyboardEvent, type SetStateAction } from 'react';
import { Link } from 'react-router';
import { isApiError, type PointRating, type RatingAnswer, type ResearchPoint, type WorkspaceId } from '@orange/sdk';
import { useConfig, usePoint, useRatePoint } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { isComposing } from '../lib/keys';
import { REASON_MAX } from './ArchiveDialog';
import { useToast } from './Toasts';
import { Dialog, ErrorState, Field, Loading, TONE_CLASSES, useErrorText } from './ui';

const ANSWERS: readonly RatingAnswer[] = ['worth', 'not_worth', 'unsure'];
const PRESETS = ['incremental', 'done_before', 'resources', 'direction'] as const;
/** What the server takes (core `MAX_KNOWN_WORK_CHARS`); a reason: `REASON_MAX`. */
const KNOWN_WORK_MAX = 200;

/** An answer that is not saved yet. */
export interface RatingDraft {
  answer: RatingAnswer | null;
  reason: string;
  known_work: string;
}

/** The words of a draft as the server takes them. */
export const ratingWords = (draft: RatingDraft) => ({
  ...(draft.reason.trim() ? { reason: draft.reason.trim() } : {}),
  ...(draft.known_work.trim() ? { known_work: draft.known_work.trim() } : {}),
});

/** Cmd/Ctrl+Enter saves an answer, but not while an input method still has the keys. */
export const isSaveKey = (e: KeyboardEvent): boolean => e.key === 'Enter' && (e.metaKey || e.ctrlKey) && !isComposing(e.nativeEvent);

/** The question, the reason and the work that has done it already. `earlier`: the answer that is being changed. */
export function RatingFields({ ws, value, earlier, onChange }: { ws: WorkspaceId; value: RatingDraft; earlier?: PointRating; onChange: (value: RatingDraft) => void }) {
  const { t } = useT();
  const passedOn = useConfig(ws).data?.explore?.use_my_reasons;
  const id = useId();
  const reason = useRef<HTMLTextAreaElement>(null);
  const byPointer = useRef(false);
  const presets = PRESETS.map((preset) => t(`web.rate.preset.${preset}`));

  const choose = (answer: RatingAnswer) => {
    // words belong to their answer: what was saved with it comes back with it, what was typed now stays
    const words = (now: string, saved: string | null | undefined, filled = false) =>
      now.trim() && now !== saved && !filled ? now : answer === earlier?.answer ? (saved ?? '') : '';
    onChange({
      answer,
      reason: words(value.reason, earlier?.reason, value.answer === 'not_worth' && presets.includes(value.reason)),
      known_work: words(value.known_work, earlier?.known_work),
    });
    if (byPointer.current) reason.current?.focus(); // with the arrow keys the user may still be choosing
  };
  const fill = (preset: string) => {
    const now = value.reason.trim();
    const text = !now || presets.includes(now) ? preset : now.includes(preset) ? now : `${now}${t('points.view.list_separator')}${preset}`;
    if (text.length <= REASON_MAX) onChange({ ...value, reason: text });
    reason.current?.focus();
  };

  return (
    <>
      <fieldset className="mb-3" onPointerDown={() => (byPointer.current = true)} onKeyDown={() => (byPointer.current = false)}>
        <legend className="mb-2 font-medium">{t('points.rating.question')}</legend>
        <div className="flex flex-wrap gap-2">
          {ANSWERS.map((answer) => (
            <label
              key={answer}
              className={`flex cursor-pointer items-center gap-2 rounded-md border px-3 py-2 ${value.answer === answer ? TONE_CLASSES.accent : 'border-stone-300 dark:border-stone-700'}`}
            >
              <input type="radio" name={`${id}-answer`} checked={value.answer === answer} onChange={() => choose(answer)} />
              {t(`points.rating.answer.${answer}`)}
            </label>
          ))}
        </div>
      </fieldset>
      {value.answer === 'not_worth' && (
        <div role="group" aria-label={t('web.rate.presets')} className="mb-3 flex flex-wrap gap-2">
          {presets.map((preset) => (
            <button key={preset} type="button" className="btn btn-sm" onClick={() => fill(preset)}>
              {preset}
            </button>
          ))}
        </div>
      )}
      <Field
        label={t('web.points.archive.reason')}
        htmlFor={`${id}-reason`}
        hint={
          passedOn === undefined ? undefined : passedOn ? (
            <>
              <span className="block">{t('web.reasons.hint')}</span>
              <span className="block">{t('web.rate.reason_hint')}</span>
            </>
          ) : (
            t('web.reasons.off')
          )
        }
      >
        <textarea ref={reason} id={`${id}-reason`} className="input min-h-16" value={value.reason} onChange={(e) => onChange({ ...value, reason: e.target.value })} maxLength={REASON_MAX} />
      </Field>
      <Field label={t('web.rate.known_work')} htmlFor={`${id}-work`} hint={t(passedOn ? 'web.rate.known_work_passed_on' : 'web.rate.known_work_hint')}>
        <input id={`${id}-work`} className="input" value={value.known_work} onChange={(e) => onChange({ ...value, known_work: e.target.value })} maxLength={KNOWN_WORK_MAX} autoComplete="off" />
      </Field>
    </>
  );
}

/**
 * Rate one research point that the user picked, or change the answer: never blind. In `RatingDialog`, and in
 * place inside the text for the explorers (`setUnsaved` then counts an edit that differs from what is saved).
 */
export function RatingForm({ ws, point, setUnsaved, onClose }: { ws: WorkspaceId; point: ResearchPoint; setUnsaved?: Dispatch<SetStateAction<number>>; onClose: () => void }) {
  const { t } = useT();
  const errorText = useErrorText();
  const toast = useToast();
  const rate = useRatePoint(ws);
  const passedOn = useConfig(ws).data?.explore?.use_my_reasons;
  const { readOnly, hint } = useReadOnly(ws);
  const earlier = point.ratings?.at(-1);
  const saved: RatingDraft = { answer: earlier?.answer ?? null, reason: earlier?.reason ?? '', known_work: earlier?.known_work ?? '' };
  const [draft, setDraft] = useState(saved);
  // the text the user has read; null after a refusal: the newest one, which is on the screen by then
  const [read, setRead] = useState(point.card_digest ?? null);
  const edited = draft.answer !== saved.answer || draft.reason.trim() !== saved.reason.trim() || draft.known_work.trim() !== saved.known_work.trim();
  useEffect(() => {
    if (!edited || !setUnsaved) return;
    setUnsaved((n) => n + 1);
    return () => setUnsaved((n) => n - 1);
  }, [edited, setUnsaved]);
  // the same answer about another text is a new answer
  const ready = draft.answer !== null && (edited || earlier?.idea.digest !== point.card_digest) && !rate.isPending && !readOnly;

  const save = () => {
    if (!ready || draft.answer === null) return;
    rate.mutate(
      { pid: point.id, answer: draft.answer, ...ratingWords(draft), digest: read ?? point.card_digest ?? '', seen_before: true },
      {
        onSuccess: ({ rating, point: now }) => {
          onClose();
          toast.push({ kind: 'success', message: t('web.rate.saved', { id: point.id }) });
          if (!rating.reason && !rating.known_work) return;
          if (now.note_withheld) toast.push({ kind: 'info', message: t('web.rate.not_passed_on', { id: point.id }) });
          else if (point.note_withheld && passedOn) toast.push({ kind: 'info', message: t('web.rate.new_words_passed_on', { id: point.id }) });
        },
        onError: (error) => {
          if (isApiError(error) && error.code === 'point.rating_changed') setRead(null);
        },
      },
    );
  };
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save();
  };
  return (
    <form
      onSubmit={submit}
      className="text-sm"
      data-testid="rating-form"
      onKeyDown={(e) => {
        if (!isSaveKey(e)) return;
        e.preventDefault();
        save();
      }}
    >
      <RatingFields ws={ws} value={draft} earlier={earlier} onChange={setDraft} />
      {rate.isError && (
        <p role="alert" className={`mb-3 rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
          {errorText(rate.error)}
        </p>
      )}
      <div className="flex flex-wrap justify-end gap-2">
        <button type="button" className="btn" onClick={onClose}>
          {t('common.cancel')}
        </button>
        <button type="submit" className="btn btn-primary" disabled={!ready} title={readOnly ? hint : undefined}>
          {t('common.save')}
        </button>
      </div>
    </form>
  );
}

/** The rating of one research point, in place: on its page (`here`) the scores and review texts stay in view. */
export function RatingDialog({ ws, pid, here = false, onClose }: { ws: WorkspaceId; pid: string; here?: boolean; onClose: () => void }) {
  const { t } = useT();
  const point = usePoint(ws, pid);
  const p = point.data;
  const rated = p?.ratings?.at(-1);
  return (
    <Dialog open onClose={onClose} title={t('web.rate.dialog_title', { id: pid })}>
      {!p ? (
        point.isError ? (
          <ErrorState error={point.error} onRetry={() => void point.refetch()} />
        ) : (
          <Loading />
        )
      ) : (
        <>
          <div className="mb-4 grid gap-1 text-sm">
            <p className="font-medium [overflow-wrap:anywhere]">{p.title}</p>
            {!here && (
              <p>
                {rated && rated.idea.digest !== p.card_digest && <span>{t('points.rating.changed')} · </span>}
                <Link to={`/w/${encodeURIComponent(ws)}/points/${encodeURIComponent(pid)}`}>{t('web.rate.open', { id: pid })}</Link>
              </p>
            )}
            <p className="muted text-xs">
              {t('web.rate.dialog_hint')} {p.ratings?.some((r) => r.not_blind === null) && t('points.rating.first_blind_stays')}
            </p>
          </div>
          <RatingForm ws={ws} point={p} onClose={onClose} />
        </>
      )}
    </Dialog>
  );
}
