import { useId, useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { useQueryClient } from '@tanstack/react-query';
import type { PointAction, PointActionRequest, PointRow, WorkspaceId } from '@orange/sdk';
import { useDirection, usePointAction, useVenues } from '../api/hooks';
import { qk } from '../api/keys';
import { useT } from '../i18n/useT';
import { allowedActions, blockedReason } from '../lib/points';
import { useToast } from './Toasts';
import { Dialog, isStaleConflict, Loading, TONE_CLASSES, useErrorText } from './ui';
import { useVenueName } from './venueNames';

type ActionPoint = Pick<PointRow, 'id' | 'title' | 'revision' | 'status' | 'pinned' | 'flags'> & {
  primary_target?: string | null;
};

/**
 * Point action buttons → `POST /workspaces/{ws}/points/{pid}/{action}` with the point's `revision`.
 * - a stale revision (409 `conflict`) says "changed elsewhere" and offers a refresh;
 * - any other refusal (409 `point.invalid_transition` …) shows the real reason;
 * - `select` first asks the user to confirm the direction and pick the primary target (plan §5.2).
 */
export function PointActions({ ws, point, size = 'sm' }: { ws: WorkspaceId; point: ActionPoint; size?: 'sm' | 'md' }) {
  const { t, label } = useT();
  const qc = useQueryClient();
  const toast = useToast();
  const errorText = useErrorText();
  const mutation = usePointAction(ws);
  const [conflict, setConflict] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [pending, setPending] = useState<PointAction | null>(null);
  const [selecting, setSelecting] = useState(false);

  const refresh = () => {
    setConflict(false);
    void qc.invalidateQueries({ queryKey: qk.points(ws) });
  };

  const run = (action: PointAction, extra?: Omit<PointActionRequest, 'revision'>) => {
    setConflict(false);
    setFailure(null);
    setPending(action);
    mutation.mutate(
      { point, action, extra },
      {
        onSuccess: () => {
          setSelecting(false);
          toast.push({ kind: 'success', message: t(`web.points.action_done.${action}`, { id: point.id }) });
        },
        onError: (err) => {
          setSelecting(false);
          if (isStaleConflict(err)) setConflict(true);
          else setFailure(errorText(err));
        },
        onSettled: () => setPending(null),
      },
    );
  };

  const actions = allowedActions(point);
  const blocked = blockedReason(point);
  const btn = size === 'sm' ? 'btn btn-sm' : 'btn';
  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap gap-1.5" role="group" aria-label={t('web.points.actions_for', { id: point.id })}>
        {actions.map((action) => (
          <button
            key={action}
            type="button"
            className={`${btn} ${action === 'verify' || action === 'select' ? 'btn-primary' : ''} ${action === 'archive' ? 'btn-danger' : ''}`}
            disabled={mutation.isPending}
            aria-busy={pending === action}
            aria-label={t(`web.points.action_aria.${action}`, { id: point.id, title: point.title })}
            onClick={() => (action === 'select' ? setSelecting(true) : run(action))}
          >
            {t(`web.points.action.${action}`)}
          </button>
        ))}
      </div>
      {blocked && size === 'md' && (
        <p className="muted text-xs" data-testid="action-blocked">
          {label(`points.transition_error.${blocked}`)}
        </p>
      )}
      {conflict && (
        <div role="alert" className={`flex flex-wrap items-center gap-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`}>
          <span>{t('web.points.conflict')}</span>
          <button type="button" className="btn btn-sm" onClick={refresh}>
            {t('web.common.refresh')}
          </button>
        </div>
      )}
      {failure && (
        <div role="alert" className={`flex flex-wrap items-center gap-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
          <span>{failure}</span>
          <button type="button" className="btn btn-sm" onClick={() => setFailure(null)}>
            {t('web.common.dismiss')}
          </button>
        </div>
      )}
      {selecting && (
        <SelectPointDialog
          ws={ws}
          point={point}
          busy={mutation.isPending}
          onClose={() => setSelecting(false)}
          onConfirm={(primaryVenue) => run('select', { direction_confirmed: true, primary_venue: primaryVenue })}
        />
      )}
    </div>
  );
}

/**
 * verified → selected (plan §5.2): the user confirms the current research direction and the
 * primary target venue; both are sent with the action (core guards `direction_not_confirmed`,
 * `primary_venue_missing`).
 */
export function SelectPointDialog({
  ws,
  point,
  busy,
  onClose,
  onConfirm,
}: {
  ws: WorkspaceId;
  point: ActionPoint;
  busy: boolean;
  onClose: () => void;
  onConfirm: (primaryVenue: string) => void;
}) {
  const { t, label } = useT();
  const direction = useDirection(ws);
  const venues = useVenues(ws);
  const venueName = useVenueName(ws);
  const targets = venues.data?.targets ?? [];
  const defaultTarget = point.primary_target ?? targets.find((x) => x.priority === 'primary')?.id ?? targets[0]?.id ?? '';
  const [confirmed, setConfirmed] = useState(false);
  const [venue, setVenue] = useState('');
  const chosen = venue || defaultTarget;
  const confirmId = useId();
  const groupId = useId();

  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (confirmed && chosen) onConfirm(chosen);
  };

  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.points.select.title', { id: point.id })}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form={`select-${point.id}`} className="btn btn-primary" disabled={!confirmed || !chosen || busy}>
            {t('web.points.select.submit')}
          </button>
        </>
      }
    >
      <form id={`select-${point.id}`} onSubmit={submit} className="grid gap-4 text-sm">
        <p className="muted">{t('web.points.select.intro', { title: point.title })}</p>
        <div>
          <p className="label">{t('web.points.select.direction')}</p>
          {direction.isPending ? (
            <Loading />
          ) : (
            <blockquote className="max-h-40 overflow-y-auto rounded-md border border-stone-200 bg-stone-50 px-3 py-2 font-serif whitespace-pre-line dark:border-stone-700 dark:bg-stone-800/50">
              {direction.data?.text || t('web.points.select.no_direction')}
            </blockquote>
          )}
          <label htmlFor={confirmId} className="mt-2 flex items-start gap-2">
            <input id={confirmId} type="checkbox" className="mt-0.5" checked={confirmed} onChange={(e) => setConfirmed(e.target.checked)} />
            <span>{t('web.points.select.confirm_direction')}</span>
          </label>
          <Link to={`/w/${encodeURIComponent(ws)}/direction`} className="text-xs">
            {t('web.points.select.edit_direction')}
          </Link>
        </div>
        <fieldset>
          <legend id={groupId} className="label">
            {t('web.points.select.primary_venue')}
          </legend>
          {venues.isPending ? (
            <Loading />
          ) : targets.length === 0 ? (
            <p className="text-amber-800 dark:text-amber-200">{t('web.points.select.no_targets')}</p>
          ) : (
            <div className="grid gap-1.5">
              {targets.map((target) => (
                <label key={target.id} className="flex items-center gap-2">
                  <input type="radio" name={`primary-${point.id}`} checked={chosen === target.id} onChange={() => setVenue(target.id)} />
                  <span>{venueName(target.id)}</span>
                  <span className="muted text-xs">({label(`venues.priority.${target.priority}`)})</span>
                </label>
              ))}
            </div>
          )}
        </fieldset>
      </form>
    </Dialog>
  );
}
