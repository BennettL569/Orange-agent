import { useId, useState, type FormEvent, type ReactNode } from 'react';
import type { ArchiveChoice } from '../api/hooks';
import { useT } from '../i18n/useT';
import { Dialog, TONE_CLASSES } from './ui';

/** One sentence is asked for; the server takes up to 2,000 characters. */
export const REASON_MAX = 300;

/**
 * Archiving asks why (optional) and has two buttons: archive (also Enter), and archive so that the idea
 * is never suggested again. Points that failed a check never come back anyway: they get the first
 * button only. One point (`PointActions`) or all ticked points (`BoardPage`).
 */
export function ArchiveDialog({
  title,
  submitLabel,
  count = 1,
  notPassed,
  busy,
  failure,
  onClose,
  onArchive,
  children,
}: {
  title: string;
  submitLabel: string;
  count?: number;
  notPassed: boolean;
  busy: boolean;
  failure?: string | null;
  onClose: () => void;
  onArchive: (choice: ArchiveChoice) => void;
  children?: ReactNode;
}) {
  const { t } = useT();
  const [reason, setReason] = useState('');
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
          <input id={`${id}-reason`} className="input w-full" value={reason} onChange={(e) => setReason(e.target.value)} maxLength={REASON_MAX} autoComplete="off" />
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

/** The reason of an archived point, changed without restoring it. */
export function ArchiveReasonDialog({
  pointId,
  initial,
  busy,
  failure,
  onClose,
  onSave,
}: {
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
  const valid = reason.trim() !== '' && reason.trim() !== initial.trim();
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
