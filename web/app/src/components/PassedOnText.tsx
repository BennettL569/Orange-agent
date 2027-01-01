import { useEffect, useId, useRef, useState, type Dispatch, type FormEvent, type SetStateAction } from 'react';
import { Link } from 'react-router';
import type { ImportedOpinions, JudgementView, NoteLine, ResearchPoint, WorkspaceId } from '@orange/sdk';
import { useClaimJudgement, useJudgement, usePoint, usePointAction, useWithholdNotes } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { isComposing } from '../lib/keys';
import { REASON_MAX } from './ArchiveDialog';
import { RatingForm } from './RatingDialog';
import { ErrorState, isStaleConflict, Loading, NotCurrentNotice, useErrorText } from './ui';

/** Whether an exploration started now passes the user's reasons on: only what was shown, and not when declined. */
export const passesOn = (view: JudgementView | undefined, notThisTime: boolean): boolean =>
  Boolean(view?.enabled && view.passed_on.count > 0 && !notThisTime);

/** Counts the sentences that are being edited and differ from what is saved: the saved one would be sent. */
type SetUnsaved = Dispatch<SetStateAction<number>>;

/**
 * What an exploration about to start tells the explorers: how many opinions, the text on demand, "not this
 * time". In the start window and on the chat's approval card. Contains a form: never put it into another one.
 * Nothing may be started while there are `unsaved` edits.
 */
export function ReasonsForStart({ ws, notThisTime, onNotThisTime, unsaved, setUnsaved, onLeave }: { ws: WorkspaceId; notThisTime: boolean; onNotThisTime: (value: boolean) => void; unsaved: number; setUnsaved: SetUnsaved; onLeave?: () => void }) {
  const { t } = useT();
  const judgement = useJudgement(ws);
  const [shown, setShown] = useState(false);
  const [asked, setAsked] = useState(false);
  const id = useId();
  const view = judgement.data;
  if (!view) {
    if (!judgement.isError) return null;
    return (
      <div data-testid="reasons-for-start" className="grid gap-1 text-sm">
        <p>{t('web.reasons.unavailable')}</p>
        <ErrorState error={judgement.error} onRetry={() => void judgement.refetch()} />
      </div>
    );
  }
  const { count } = view.passed_on;
  const asks = view.imported !== null && view.imported.mine === null;
  if (asks && !asked) setAsked(true);
  // `asked`: the question was just answered; what holds now stays, so that a wrong click can be undone (`shown`: the
  // text says it). `shown`: the last line was just withheld; keep the text, so that it can be undone
  if (count === 0 && !asked && !shown) return null;
  return (
    <div data-testid="reasons-for-start" className="grid gap-2 border-t border-stone-200 pt-3 text-sm dark:border-stone-700">
      {view.imported && (asks || (asked && !shown)) && <ImportedReasons ws={ws} imported={view.imported} />}
      {!view.enabled && count > 0 && (
        <p>
          {t('web.reasons.off')}{' '}
          <Link className="underline" to={`/w/${encodeURIComponent(ws)}/settings#settings-research`} onClick={onLeave}>
            {t('web.reasons.change')}
          </Link>
        </p>
      )}
      {view.enabled && (count > 0 || shown) && (
        <>
          <p>{count === 0 ? t('explore.judgement.nothing') : notThisTime ? t('web.reasons.told_not_now') : t('web.reasons.told', { count })}</p>
          <div className="flex flex-wrap items-center gap-x-4 gap-y-2">
            <button type="button" className="btn btn-sm" aria-expanded={shown} aria-controls={`${id}-text`} onClick={() => setShown(!shown)}>
              {t(shown ? 'web.reasons.hide' : 'web.reasons.show')}
            </button>
            {count > 0 && (
              <label className="flex items-center gap-2">
                <input type="checkbox" checked={notThisTime} onChange={(e) => onNotThisTime(e.target.checked)} />
                {t('web.reasons.not_this_time')}
              </label>
            )}
          </div>
          {/* up to 15 lines: the buttons of the window stay near; hiding the text does not drop an edit */}
          <div id={`${id}-text`} hidden={!shown} className="max-h-[45vh] overflow-y-auto p-1">
            {(shown || unsaved > 0) && <PassedOnText ws={ws} notThisTime={notThisTime} setUnsaved={setUnsaved} />}
          </div>
          {unsaved > 0 && (
            <p role="status" className="text-amber-800 dark:text-amber-300">
              {t('web.reasons.unsaved')}
            </p>
          )}
        </>
      )}
    </div>
  );
}

/** Whose the reasons in an imported project are: not used until answered; the answer can be changed. */
export function ImportedReasons({ ws, imported }: { ws: WorkspaceId; imported: ImportedOpinions }) {
  const { t } = useT();
  const claim = useClaimJudgement(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const errorText = useErrorText();
  const said = useRef<HTMLParagraphElement>(null); // takes the focus: the button that had it is gone after the answer
  const answers = imported.mine === null ? [true, false] : [!imported.mine];
  const text = imported.mine === null ? 'imported' : imported.mine ? 'imported_mine' : 'imported_not_mine';
  return (
    <div className="grid gap-2">
      <p ref={said} tabIndex={-1} className="outline-none">
        {t(`web.reasons.${text}`, { ratings: imported.ratings, reasons: imported.reasons })}
      </p>
      <div className="flex flex-wrap gap-2">
        {answers.map((mine) => (
          <button key={String(mine)} type="button" className="btn btn-sm" disabled={claim.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => claim.mutate(mine, { onSuccess: () => said.current?.focus() })}>
            {t(mine ? 'web.reasons.mine' : 'web.reasons.not_mine')}
          </button>
        ))}
      </div>
      {claim.isError && (
        <p role="alert" className="text-red-700 dark:text-red-300">
          {errorText(claim.error)}
        </p>
      )}
    </div>
  );
}

/**
 * The text the explorers get about the user's opinions, word for word, with what is held back. A line can be
 * edited where it was typed (one research point: its rating or its reason for archiving), held back, and passed on
 * again. `notThisTime`: the user has just declined for the exploration about to start.
 */
export function PassedOnText({ ws, notThisTime = false, setUnsaved }: { ws: WorkspaceId; notThisTime?: boolean; setUnsaved?: SetUnsaved }) {
  const { t } = useT();
  const judgement = useJudgement(ws);
  const withhold = useWithholdNotes(ws);
  const errorText = useErrorText();
  // the line whose button was just pressed: it moves to the other list, and the focus follows
  const [moved, setMoved] = useState<string | null>(null);
  if (judgement.isPending) return <Loading />;
  const retry = () => void judgement.refetch();
  if (!judgement.data) return <ErrorState error={judgement.error} onRetry={retry} />;
  const { enabled, passed_on: passedOn, withheld, imported } = judgement.data;
  const row = (line: NoteLine, held: boolean) => {
    const key = line.ids.join(',');
    return (
      <NoteRow
        key={key}
        ws={ws}
        line={line}
        withheld={held}
        busy={withhold.isPending}
        focus={moved === key}
        setUnsaved={setUnsaved}
        onToggle={() => withhold.mutate({ ids: line.ids, withheld: !held }, { onSuccess: () => setMoved(key) })}
      />
    );
  };
  return (
    <div className="grid gap-3 text-sm" data-testid="passed-on-text">
      {judgement.isError && <NotCurrentNotice error={judgement.error} onRetry={retry} />}
      {enabled ? (
        passedOn.lines.length > 0 && !notThisTime && <p className="muted text-xs">{t('explore.judgement.intro')}</p>
      ) : (
        <p>
          {t('web.reasons.off')} {passedOn.lines.length > 0 && t('explore.judgement.would_be')}
        </p>
      )}
      {passedOn.lines.length > 0 ? <ul className="grid gap-3">{passedOn.lines.map((line) => row(line, false))}</ul> : <p>{t('explore.judgement.nothing')}</p>}
      {passedOn.left_out > 0 && !notThisTime && <p className="muted text-xs">{t('explore.judgement.left_out', { count: passedOn.left_out })}</p>}
      {withheld.length > 0 && (
        <div className="grid gap-2">
          <p role="status">{t('web.reasons.withheld')}</p>
          <ul className="grid gap-3">{withheld.map((line) => row(line, true))}</ul>
        </div>
      )}
      {withhold.isError && (
        <p role="alert" className="text-red-700 dark:text-red-300">
          {errorText(withhold.error)}
        </p>
      )}
      {imported !== null && imported.mine !== null && <ImportedReasons ws={ws} imported={imported} />}
      {!notThisTime && <p className="muted text-xs">{t('explore.judgement.scope')}</p>}
    </div>
  );
}

function NoteRow({ ws, line, withheld, busy, focus, setUnsaved, onToggle }: { ws: WorkspaceId; line: NoteLine; withheld: boolean; busy: boolean; focus: boolean; setUnsaved?: SetUnsaved; onToggle: () => void }) {
  const { t } = useT();
  const { readOnly, hint } = useReadOnly(ws);
  const [editing, setEditing] = useState(false);
  const toggle = useRef<HTMLButtonElement>(null);
  const edit = useRef<HTMLButtonElement>(null);
  const edited = useRef(false);
  useEffect(() => {
    if (focus) toggle.current?.focus();
  }, [focus]);
  useEffect(() => {
    if (edited.current && !editing) edit.current?.focus();
    edited.current = editing;
  }, [editing]);
  const ids = line.ids.join(', ');
  const [only] = line.ids;
  const button = { type: 'button', className: 'btn btn-sm', disabled: readOnly, title: readOnly ? hint : undefined } as const;
  return (
    <li className="grid gap-1.5">
      <p className={`font-mono text-xs [overflow-wrap:anywhere] whitespace-pre-wrap ${withheld ? 'muted' : ''}`}>{line.text}</p>
      {editing && only ? (
        <EditLine ws={ws} pid={only} source={line.source} setUnsaved={setUnsaved} onClose={() => setEditing(false)} />
      ) : (
        <div className="flex flex-wrap items-center gap-2">
          {!withheld && line.ids.length === 1 && (
            <button {...button} ref={edit} aria-label={t(line.source === 'rating' ? 'web.rate.change_aria' : 'web.points.archive.edit_aria', { id: only! })} onClick={() => setEditing(true)}>
              {t('web.points.archive.edit')}
            </button>
          )}
          <button {...button} ref={toggle} disabled={busy || readOnly} aria-label={t(withheld ? 'web.reasons.undo_aria' : 'web.reasons.withhold_aria', { ids })} onClick={onToggle}>
            {t(withheld ? 'web.reasons.undo' : 'web.reasons.withhold')}
          </button>
        </div>
      )}
    </li>
  );
}

/**
 * Edit the sentence in place: a dialog would close together with the start window on Escape. The focus is inside from
 * the first moment, so that Escape ends the edit and not the window around it.
 */
function EditLine({ ws, pid, source, setUnsaved, onClose }: { ws: WorkspaceId; pid: string; source: NoteLine['source']; setUnsaved?: SetUnsaved; onClose: () => void }) {
  const point = usePoint(ws, pid);
  const box = useRef<HTMLDivElement>(null);
  const loaded = point.data !== undefined;
  useEffect(() => (box.current?.querySelector('textarea') ?? box.current)?.focus(), [loaded]);
  const Form = source === 'rating' ? RatingForm : EditReasonForm;
  return (
    <div
      ref={box}
      tabIndex={-1}
      className="outline-none"
      onKeyDown={(e) => {
        if (e.key !== 'Escape' || isComposing(e.nativeEvent)) return;
        e.stopPropagation();
        onClose();
      }}
    >
      {point.data ? (
        <Form ws={ws} point={point.data} setUnsaved={setUnsaved} onClose={onClose} />
      ) : point.isPending ? (
        <Loading />
      ) : (
        <ErrorState error={point.error} onRetry={() => void point.refetch()} />
      )}
    </div>
  );
}

function EditReasonForm({ ws, point, setUnsaved, onClose }: { ws: WorkspaceId; point: ResearchPoint; setUnsaved?: SetUnsaved; onClose: () => void }) {
  const { t } = useT();
  const errorText = useErrorText();
  const save = usePointAction(ws);
  const initial = point.archive_reason ?? '';
  const [reason, setReason] = useState(initial);
  const id = useId();
  const changed = reason.trim() !== initial.trim();
  useEffect(() => {
    if (!changed || !setUnsaved) return;
    setUnsaved((n) => n + 1);
    return () => setUnsaved((n) => n - 1);
  }, [changed, setUnsaved]);
  const submit = (e: FormEvent) => {
    e.preventDefault();
    save.mutate({ point, action: 'archive', extra: { reason: reason.trim() } }, { onSuccess: onClose });
  };
  return (
    <form onSubmit={submit} className="grid gap-2">
      <label htmlFor={id} className="label">
        {t('web.points.archive.edit_label')}
      </label>
      <textarea id={id} className="input min-h-16 w-full" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={Math.max(REASON_MAX, initial.length)} />
      {save.isError && (
        <p role="alert" className="text-red-700 dark:text-red-300">
          {isStaleConflict(save.error) ? t('web.points.archive.edit_conflict') : errorText(save.error)}
        </p>
      )}
      <div className="flex flex-wrap gap-2">
        <button type="submit" className="btn btn-primary btn-sm" disabled={save.isPending || !changed}>
          {t('common.save')}
        </button>
        <button type="button" className="btn btn-sm" onClick={onClose}>
          {t('common.cancel')}
        </button>
      </div>
    </form>
  );
}
