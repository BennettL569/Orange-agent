import { useId, useState, type FormEvent, type ReactNode } from 'react';
import type { ResearchPoint, WorkspaceId } from '@orange/sdk';
import { useConfig, usePoint, usePointAction, type ArchiveChoice } from '../api/hooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { failedCheck } from '../lib/points';
import { useToast } from './Toasts';
import { Dialog, isStaleConflict, TONE_CLASSES, useErrorText } from './ui';

/** One sentence is asked for; the server takes up to 2,000 characters. */
export const REASON_MAX = 300;

/** While the project passes reasons on: say so where one is typed. */
function PassedOnHint({ ws }: { ws: WorkspaceId }) {
  const { t } = useT();
  return useConfig(ws).data?.explore?.use_my_reasons ? <p className="muted mt-1 text-xs">{t('web.reasons.hint')}</p> : null;
}

/**
 * Archiving asks why (optional) and has two buttons: archive (also Enter), and archive so that the idea
 * is never suggested again. Points that failed a check never come back anyway: they get the first
 * button only. One point (`ArchivePointDialog`) or all ticked points (`BoardPage`). `initial`: what the
 * field holds until the user types.
 */
export function ArchiveDialog({
  ws,
  title,
  submitLabel,
  count = 1,
  initial = '',
  notPassed,
  busy,
  failure,
  onClose,
  onArchive,
  children,
}: {
  ws: WorkspaceId;
  title: string;
  submitLabel: string;
  count?: number;
  initial?: string;
  notPassed: boolean;
  busy: boolean;
  failure?: string | null;
  onClose: () => void;
  onArchive: (choice: ArchiveChoice) => void;
  children?: ReactNode;
}) {
  const { t } = useT();
  const [typed, setTyped] = useState<string | null>(null);
  const reason = typed ?? initial;
  const id = useId();
  const archive = (neverAgain: boolean) =>
    onArchive({ ...(reason.trim() ? { reason: reason.trim() } : {}), ...(neverAgain ? { negative_memory: true } : {}) });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (!busy) archive(false);
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={title}
      footer={
        <div className="flex flex-wrap justify-end gap-2">
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form={`${id}-form`} className="btn btn-danger" disabled={busy} data-testid="archive-confirm">
            {submitLabel}
          </button>
          {!notPassed && (
            <button type="button" className="btn btn-danger" disabled={busy} onClick={() => archive(true)} aria-describedby={`${id}-hint`} data-testid="archive-never-again">
              {t('web.points.archive.never_again')}
            </button>
          )}
        </div>
      }
    >
      <form id={`${id}-form`} onSubmit={submit} className="grid gap-3 text-sm">
        {children}
        <div>
          <label htmlFor={`${id}-reason`} className="label">
            {t('web.points.archive.reason')}
          </label>
          <input id={`${id}-reason`} className="input w-full" value={reason} onChange={(e) => setTyped(e.target.value)} maxLength={REASON_MAX} autoComplete="off" />
          <PassedOnHint ws={ws} />
        </div>
        {notPassed ? (
          <p className="muted text-xs">{t('web.points.archive.not_passed', { count })}</p>
        ) : (
          <p className="muted text-xs">
            <span className="font-medium">{t('web.points.archive.never_again')}</span>
            <span id={`${id}-hint`} className="block">
              {t('web.points.archive.never_again_hint')}
            </span>
          </p>
        )}
        {failure && (
          <p role="alert" className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
            {failure}
          </p>
        )}
      </form>
    </Dialog>
  );
}

/**
 * Archive one point. The dialog reads the point itself and stays open after a refusal, so what the user typed
 * survives a change made elsewhere. A page whose cards move with the status (the board) must render it
 * outside the card.
 */
export function ArchivePointDialog({ ws, point: shown, onClose }: { ws: WorkspaceId; point: Pick<ResearchPoint, 'id' | 'revision' | 'status'>; onClose: () => void }) {
  const { t } = useT();
  const toast = useToast();
  const errorText = useErrorText();
  const mutation = usePointAction(ws);
  const { readOnly } = useReadOnly(ws);
  const latest = usePoint(ws, shown.id).data;
  const point = latest && latest.revision > shown.revision ? latest : shown;
  const rating = latest?.ratings?.at(-1);
  const [failure, setFailure] = useState<string | null>(null);
  const archive = (choice: ArchiveChoice) => {
    if (readOnly) return;
    setFailure(null);
    mutation.mutate(
      { point, action: 'archive', extra: choice },
      {
        onSuccess: (updated) => {
          onClose();
          toast.push({ kind: 'success', message: t(updated?.negative_memory ? 'web.points.archive.done_blocked' : 'web.points.action_done.archive', { id: point.id }) });
        },
        onError: (err) => setFailure(isStaleConflict(err) ? t('web.points.archive.conflict') : errorText(err)),
      },
    );
  };
  return (
    <ArchiveDialog
      ws={ws}
      title={t('web.points.archive.title', { id: point.id })}
      submitLabel={t('web.points.archive.submit')}
      initial={(rating?.answer === 'not_worth' && rating.reason) || ''}
      notPassed={failedCheck(point.status)}
      busy={mutation.isPending || readOnly}
      failure={failure}
      onClose={onClose}
      onArchive={archive}
    />
  );
}

/** The reason of an archived point, changed or removed without restoring it. */
export function ArchiveReasonDialog({
  ws,
  pointId,
  initial,
  busy,
  failure,
  onClose,
  onSave,
}: {
  ws: WorkspaceId;
  pointId: string;
  initial: string;
  busy: boolean;
  failure?: string | null;
  onClose: () => void;
  onSave: (reason: string) => void;
}) {
  const { t } = useT();
  const [reason, setReason] = useState(initial);
  const id = useId();
  const valid = reason.trim() !== initial.trim();
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (valid && !busy) onSave(reason.trim());
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.points.archive.edit_title', { id: pointId })}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form={`${id}-form`} className="btn btn-primary" disabled={!valid || busy}>
            {t('common.save')}
          </button>
        </>
      }
    >
      <form id={`${id}-form`} onSubmit={submit} className="grid gap-3 text-sm">
        <div>
          <label htmlFor={`${id}-reason`} className="label">
            {t('web.points.archive.edit_label')}
          </label>
          {/* a reason typed in the CLI may be longer: it can be kept or shortened */}
          <textarea id={`${id}-reason`} className="input min-h-16 w-full" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={Math.max(REASON_MAX, initial.length)} />
          <PassedOnHint ws={ws} />
        </div>
        {failure && (
          <p role="alert" className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
            {failure}
          </p>
        )}
      </form>
    </Dialog>
  );
}
