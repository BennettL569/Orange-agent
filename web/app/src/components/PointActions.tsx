import { Fragment, useEffect, useId, useRef, useState, type FormEvent, type KeyboardEvent } from 'react';
import { Link } from 'react-router';
import { useQueryClient } from '@tanstack/react-query';
import type { ExploreDepth, PointAction, PointActionRequest, PointRow, PointStage, WorkspaceId } from '@orange/sdk';
import { useDirection, usePointAction, useRevisePoint, useVenues } from '../api/hooks';
import { qk } from '../api/keys';
import { useReadOnly } from '../api/useReadOnly';
import { useT } from '../i18n/useT';
import { allowedActions, blockedReason, failedCheck, isBackwardStage, WORK_STAGES } from '../lib/points';
import { ArchiveDialog } from './ArchiveDialog';
import { useToast } from './Toasts';
import { Dialog, isStaleConflict, Loading, TONE_CLASSES, useErrorText } from './ui';
import { useOwnMark, useVenueName } from './venueNames';

type ActionPoint = Pick<PointRow, 'id' | 'title' | 'revision' | 'status' | 'pinned' | 'flags'> & {
  primary_target?: string | null;
  stage?: PointStage | null;
  can_revise?: boolean;
  revision_pending?: boolean | null;
};

/** Actions that open a dialog first instead of running at once. */
const DIALOG_ACTIONS: ReadonlySet<PointAction> = new Set(['select', 'advance_stage', 'complete', 'archive', 'purge']);

/**
 * Point action buttons → `POST /workspaces/{ws}/points/{pid}/{action}` with the point's `revision`.
 * - a stale revision (409 `conflict`) says "changed elsewhere" and offers a refresh;
 * - any other refusal (409 `point.invalid_transition` …) shows the real reason;
 * - `select` first asks the user to confirm the direction and pick the primary target (plan §5.2);
 * - `advance_stage` asks for the stage (going back needs a reason), `complete` for a confirmation
 *   (completed is final: the point cannot return to a work stage), `archive` for the reason and
 *   whether the idea may come back, `purge` for the point id.
 */
export function PointActions({
  ws,
  point,
  size = 'sm',
  onPurged,
}: {
  ws: WorkspaceId;
  point: ActionPoint;
  size?: 'sm' | 'md';
  /** Called after a purge (the point no longer exists: a detail page navigates away). */
  onPurged?: () => void;
}) {
  const { t, label } = useT();
  const qc = useQueryClient();
  const toast = useToast();
  const errorText = useErrorText();
  const mutation = usePointAction(ws);
  const revise = useRevisePoint(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const [conflict, setConflict] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [pending, setPending] = useState<PointAction | null>(null);
  const [dialog, setDialog] = useState<PointAction | null>(null);
  const [reviseOpen, setReviseOpen] = useState(false);
  const actionsRef = useRef<HTMLDivElement>(null);
  const wasReviseOpen = useRef(false);
  const focusActionsOnClose = useRef(false);

  useEffect(() => {
    const closed = wasReviseOpen.current && !reviseOpen;
    wasReviseOpen.current = reviseOpen;
    if (!closed) return;
    const started = focusActionsOnClose.current;
    focusActionsOnClose.current = false;
    // After starting revision (or when `can_revise` turned false while the dialog was open),
    // the trigger button is gone so Dialog's cleanup lets focus fall to `document.body`.
    if (started || !document.activeElement || document.activeElement === document.body) {
      actionsRef.current?.focus({ preventScroll: true });
    }
  }, [reviseOpen]);

  const refresh = () => {
    setConflict(false);
    void qc.invalidateQueries({ queryKey: qk.points(ws) });
  };

  const run = (action: PointAction, extra?: Omit<PointActionRequest, 'revision'>, depth?: ExploreDepth) => {
    if (readOnly) return;
    setConflict(false);
    setFailure(null);
    setPending(action);
    mutation.mutate(
      { point, action, extra, ...(depth ? { depth } : {}) },
      {
        onSuccess: (updated) => {
          setDialog(null);
          const done = action === 'archive' && updated?.negative_memory ? 'web.points.archive.done_blocked' : `web.points.action_done.${action}`;
          toast.push({ kind: 'success', message: t(done, { id: point.id }) });
          // after a select the server may start the fine assessment against the primary venue (plan D11a)
          const fine = action === 'select' ? updated?.fine_assessment : null;
          if (fine?.planned) toast.push({ kind: 'info', message: t('web.points.fine_assessment.planned', { id: point.id }) });
          else if (fine?.reason === 'venue_not_found') toast.push({ kind: 'info', message: t('web.points.fine_assessment.venue_not_found') });
          else if (fine?.reason === 'legacy_scores') toast.push({ kind: 'info', message: t('web.points.fine_assessment.legacy_scores', { id: point.id }) });
          else if (fine?.reason === 'tier_target') toast.push({ kind: 'info', message: t('web.points.fine_assessment.tier_target') });
          if (action === 'purge') onPurged?.();
        },
        onError: (err) => {
          // the archive dialog stays open: the sentence the user typed is not lost
          if (action !== 'archive') setDialog(null);
          if (isStaleConflict(err)) setConflict(true);
          else setFailure(errorText(err));
        },
        onSettled: () => setPending(null),
      },
    );
  };

  const runRevise = (depth: ReviseDepth) => {
    if (readOnly || !canRevise) return;
    setConflict(false);
    setFailure(null);
    revise.mutate(
      { point, depth },
      {
        onSuccess: (job) => {
          focusActionsOnClose.current = true;
          setReviseOpen(false);
          toast.push({ kind: 'success', message: t('web.points.revise.started', { id: point.id, job: job.id }) });
        },
        onError: (err) => {
          setReviseOpen(false);
          if (isStaleConflict(err)) setConflict(true);
          else setFailure(errorText(err));
        },
      },
    );
  };

  const actions = allowedActions(point);
  const blocked = blockedReason(point);
  const canRevise = Boolean(point.can_revise);
  const hasVerify = actions.includes('verify');
  const busy = mutation.isPending || revise.isPending;
  const btn = size === 'sm' ? 'btn btn-sm' : 'btn';
  const reviseButton = canRevise ? (
    <button
      key="revise"
      type="button"
      className={btn}
      disabled={busy || readOnly}
      title={readOnly ? hint : undefined}
      aria-busy={revise.isPending}
      aria-label={t('web.points.action_aria.revise', { id: point.id, title: point.title })}
      onClick={() => {
        if (readOnly) return;
        setReviseOpen(true);
      }}
    >
      {t('web.points.action.revise')}
    </button>
  ) : null;
  return (
    <div className="flex flex-col gap-2">
      <div
        ref={actionsRef}
        tabIndex={-1}
        className="flex flex-wrap gap-1.5 rounded-md focus:not-focus-visible:outline-none"
        role="group"
        aria-label={t('web.points.actions_for', { id: point.id })}
      >
        {!hasVerify && reviseButton}
        {actions.map((action) => {
          const button = (
            <button
              key={action}
              type="button"
              className={`${btn} ${action === 'verify' || action === 'select' || action === 'start_work' ? 'btn-primary' : ''} ${action === 'archive' || action === 'purge' ? 'btn-danger' : ''}`}
              disabled={busy || readOnly}
              title={readOnly ? hint : undefined}
              aria-busy={pending === action}
              aria-label={t(`web.points.action_aria.${action}`, { id: point.id, title: point.title })}
              onClick={() => (DIALOG_ACTIONS.has(action) ? setDialog(action) : run(action))}
            >
              {t(`web.points.action.${action}`)}
            </button>
          );
          if (action !== 'verify') return button;
          // one click verifies at the project's default depth; ▾ picks another depth (plan §5.2)
          return (
            <Fragment key={action}>
              <span className="inline-flex items-stretch gap-0.5">
                {button}
                <VerifyDepthMenu pointId={point.id} size={size} disabled={busy || readOnly} title={readOnly ? hint : undefined} onPick={(depth) => run('verify', undefined, depth)} />
              </span>
              {reviseButton}
            </Fragment>
          );
        })}
      </div>
      {blocked && size === 'md' && (
        <p className="muted text-xs" data-testid="action-blocked">
          {label(`points.transition_error.${blocked}`)}
        </p>
      )}
      {conflict && dialog !== 'archive' && (
        <div role="alert" className={`flex flex-wrap items-center gap-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`}>
          <span>{t('web.points.conflict')}</span>
          <button type="button" className="btn btn-sm" onClick={refresh}>
            {t('web.common.refresh')}
          </button>
        </div>
      )}
      {failure && dialog !== 'archive' && (
        <div role="alert" className={`flex flex-wrap items-center gap-2 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
          <span>{failure}</span>
          <button type="button" className="btn btn-sm" onClick={() => setFailure(null)}>
            {t('web.common.dismiss')}
          </button>
        </div>
      )}
      {dialog === 'select' && (
        <SelectPointDialog
          ws={ws}
          point={point}
          busy={mutation.isPending}
          onClose={() => setDialog(null)}
          onConfirm={(primaryVenue) => run('select', { direction_confirmed: true, primary_venue: primaryVenue })}
        />
      )}
      {dialog === 'advance_stage' && (
        <StageDialog
          point={point}
          busy={mutation.isPending}
          onClose={() => setDialog(null)}
          onConfirm={(stage, reason) => run('advance_stage', reason ? { stage, reason } : { stage })}
        />
      )}
      {dialog === 'complete' && (
        <CompleteDialog point={point} busy={mutation.isPending} onClose={() => setDialog(null)} onConfirm={() => run('complete')} />
      )}
      {dialog === 'archive' && (
        <ArchiveDialog
          title={t('web.points.archive.title', { id: point.id })}
          submitLabel={t('web.points.archive.submit')}
          notPassed={failedCheck(point.status)}
          busy={mutation.isPending}
          failure={conflict ? t('web.points.archive.conflict') : failure}
          onClose={() => setDialog(null)}
          onArchive={(choice) => run('archive', choice)}
        />
      )}
      {dialog === 'purge' && (
        <PurgeDialog point={point} busy={mutation.isPending} onClose={() => setDialog(null)} onConfirm={() => run('purge', { confirm: true })} />
      )}
      {reviseOpen && (
        <RevisePointDialog
          point={point}
          busy={revise.isPending}
          readOnly={readOnly}
          readOnlyHint={hint}
          onClose={() => setReviseOpen(false)}
          onConfirm={runRevise}
        />
      )}
    </div>
  );
}

const REVISE_DEPTHS = ['standard', 'deep'] as const satisfies readonly ExploreDepth[];
export type ReviseDepth = (typeof REVISE_DEPTHS)[number];

/**
 * On-demand revision of an eligible agent point from its stored reasoning defects
 * (`orange point verify <pid> --revise`): explains what happens, notes the model-call cost,
 * and lets the user choose `standard` (default) or `deep` depth (not `quick`).
 */
export function RevisePointDialog({
  point,
  busy,
  readOnly,
  readOnlyHint,
  onClose,
  onConfirm,
}: {
  point: ActionPoint;
  busy: boolean;
  readOnly: boolean;
  readOnlyHint?: string;
  onClose: () => void;
  onConfirm: (depth: ReviseDepth) => void;
}) {
  const { t } = useT();
  const [depth, setDepth] = useState<ReviseDepth>('standard');
  const canRevise = Boolean(point.can_revise);
  const unavailable = !canRevise && !busy;
  const formId = `revise-${point.id}`;
  const unavailableId = `${formId}-unavailable`;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (readOnly || busy || !canRevise) return;
    onConfirm(depth);
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.points.revise.title', { id: point.id })}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button
            type="submit"
            form={formId}
            className="btn btn-primary"
            disabled={busy || readOnly || !canRevise}
            title={readOnly ? readOnlyHint : unavailable ? t('web.points.revise.unavailable') : undefined}
            aria-describedby={unavailable ? unavailableId : undefined}
            aria-busy={busy}
            data-testid="revise-start"
          >
            {t('web.points.revise.submit')}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} className="grid gap-3 text-sm">
        <p>{t('web.points.revise.intro')}</p>
        {unavailable && (
          <p
            id={unavailableId}
            role="status"
            data-testid="revise-unavailable"
            className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`}
          >
            {t('web.points.revise.unavailable')}
          </p>
        )}
        <fieldset className="grid gap-2">
          <legend className="label">{t('web.points.revise.depth')}</legend>
          {REVISE_DEPTHS.map((d) => (
            <label key={d} className="flex items-start gap-2">
              <input
                type="radio"
                name={`revise-depth-${point.id}`}
                className="mt-1"
                checked={depth === d}
                onChange={() => setDepth(d)}
              />
              <span>
                <span className="font-medium">{t(`web.explore.depth.${d}`)}</span>
                <span className="muted block text-xs">{t(`web.points.revise.depth_hint.${d}`)}</span>
              </span>
            </label>
          ))}
        </fieldset>
        <p className="muted text-xs">{t('web.points.revise.cost_note')}</p>
      </form>
    </Dialog>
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
  const ownMark = useOwnMark();
  const ownName = (id: string) => {
    const profile = venues.data?.profiles.find((p) => p.id === id);
    return profile ? ownMark(profile) : venueName(id);
  };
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
                  <span>{ownName(target.id)}</span>
                  <span className="muted text-xs">({label(`venues.priority.${target.priority}`)})</span>
                </label>
              ))}
            </div>
          )}
          <Link to={`/w/${encodeURIComponent(ws)}/venues`} className="mt-1 inline-block text-xs">
            {t('web.venues.manage')}
          </Link>
        </fieldset>
      </form>
    </Dialog>
  );
}

/**
 * in_progress → another work stage (plan §5.2: planning → experimenting → analyzing → writing →
 * reviewing; stages may be skipped). Going back to an earlier stage needs a reason (core guard
 * `stage_backward_needs_reason`).
 */
export function StageDialog({
  point,
  busy,
  onClose,
  onConfirm,
}: {
  point: ActionPoint;
  busy: boolean;
  onClose: () => void;
  onConfirm: (stage: PointStage, reason: string) => void;
}) {
  const { t, label } = useT();
  const current = point.stage ?? null;
  const next = WORK_STAGES.find((s) => current && WORK_STAGES.indexOf(s) > WORK_STAGES.indexOf(current as (typeof WORK_STAGES)[number]));
  const [stage, setStage] = useState<PointStage>(next ?? WORK_STAGES[0]);
  const [reason, setReason] = useState('');
  const backward = isBackwardStage(current, stage);
  const unchanged = stage === current;
  const reasonId = useId();
  const formId = `stage-${point.id}`;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (unchanged || (backward && !reason.trim())) return;
    onConfirm(stage, reason.trim());
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.points.stage.title', { id: point.id })}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form={formId} className="btn btn-primary" disabled={busy || unchanged || (backward && !reason.trim())}>
            {t('web.points.stage.submit')}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} className="grid gap-3 text-sm">
        <p className="muted">{current ? t('web.points.stage.current', { stage: label(`points.stage.${current}`) }) : t('web.points.stage.none')}</p>
        <fieldset className="grid gap-1.5">
          <legend className="label">{t('web.points.stage.choose')}</legend>
          {WORK_STAGES.map((s) => (
            <label key={s} className="flex items-center gap-2">
              <input type="radio" name={`stage-${point.id}`} checked={stage === s} onChange={() => setStage(s)} disabled={s === current} />
              <span>{label(`points.stage.${s}`)}</span>
              {s === current && <span className="muted text-xs">({t('web.points.stage.is_current')})</span>}
            </label>
          ))}
        </fieldset>
        <div>
          <label htmlFor={reasonId} className="label">
            {backward ? t('web.points.stage.reason_required') : t('web.points.stage.reason_optional')}
          </label>
          <textarea
            id={reasonId}
            className="input min-h-16 w-full"
            value={reason}
            onChange={(e) => setReason(e.target.value)}
            required={backward}
            maxLength={2000}
          />
        </div>
      </form>
    </Dialog>
  );
}

/** in_progress → completed asks first, like `orange point complete`: a completed point never returns to a work stage. */
export function CompleteDialog({ point, busy, onClose, onConfirm }: { point: ActionPoint; busy: boolean; onClose: () => void; onConfirm: () => void }) {
  const { t } = useT();
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.points.complete.title', { id: point.id })}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="button" className="btn btn-primary" disabled={busy} onClick={onConfirm}>
            {t('web.points.complete.submit')}
          </button>
        </>
      }
    >
      <p className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`}>{t('web.points.complete.body', { id: point.id, title: point.title })}</p>
    </Dialog>
  );
}

/** archived → deleted for good (cannot be undone): the user types the point id to confirm. */
export function PurgeDialog({ point, busy, onClose, onConfirm }: { point: ActionPoint; busy: boolean; onClose: () => void; onConfirm: () => void }) {
  const { t } = useT();
  const [typed, setTyped] = useState('');
  const inputId = useId();
  const matches = typed.trim().toUpperCase() === point.id.toUpperCase();
  const formId = `purge-${point.id}`;
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (matches) onConfirm();
  };
  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.points.purge.title', { id: point.id })}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form={formId} className="btn btn-danger" disabled={!matches || busy}>
            {t('web.points.purge.submit')}
          </button>
        </>
      }
    >
      <form id={formId} onSubmit={submit} className="grid gap-3 text-sm">
        <p className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>{t('web.points.purge.warning', { id: point.id, title: point.title })}</p>
        <div>
          <label htmlFor={inputId} className="label">
            {t('web.points.purge.type_id', { id: point.id })}
          </label>
          <input id={inputId} className="input w-full font-mono" value={typed} onChange={(e) => setTyped(e.target.value)} autoComplete="off" />
        </div>
      </form>
    </Dialog>
  );
}

const DEPTHS: readonly ExploreDepth[] = ['quick', 'standard', 'deep'];

/**
 * The "▾" next to "Verify": verify at a chosen depth (quick / standard / deep, plan §5.2) instead of the
 * project's default. A menu button (`aria-haspopup="menu"`); arrow keys move between the items, Escape
 * or a click outside closes it.
 */
export function VerifyDepthMenu({
  pointId,
  size,
  disabled,
  title,
  onPick,
}: {
  pointId: string;
  size: 'sm' | 'md';
  disabled: boolean;
  title?: string;
  onPick: (depth: ExploreDepth) => void;
}) {
  const { t } = useT();
  const [open, setOpen] = useState(false);
  const wrap = useRef<HTMLSpanElement>(null);
  const toggle = useRef<HTMLButtonElement>(null);
  const menuId = useId();
  const items = () => Array.from(wrap.current?.querySelectorAll<HTMLButtonElement>('[role="menuitem"]') ?? []);
  useEffect(() => {
    if (!open) return;
    items()[0]?.focus();
    const onDown = (e: MouseEvent) => {
      if (wrap.current && !wrap.current.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener('mousedown', onDown);
    return () => document.removeEventListener('mousedown', onDown);
  }, [open]);
  const onKeyDown = (e: KeyboardEvent<HTMLSpanElement>) => {
    if (!open) return;
    if (e.key === 'Escape') {
      e.preventDefault();
      e.stopPropagation();
      setOpen(false);
      toggle.current?.focus();
      return;
    }
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault();
      const list = items();
      const at = list.findIndex((el) => el === document.activeElement);
      const next = e.key === 'ArrowDown' ? (at + 1) % list.length : (at - 1 + list.length) % list.length;
      list[next]?.focus();
    }
  };
  return (
    <span ref={wrap} className="relative inline-flex" onKeyDown={onKeyDown}>
      <button
        ref={toggle}
        type="button"
        className={`${size === 'sm' ? 'btn btn-sm' : 'btn'} btn-primary px-1.5`}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={t('web.points.verify_depth.menu', { id: pointId })}
        disabled={disabled}
        title={title}
        onClick={() => setOpen((o) => !o)}
      >
        <span aria-hidden="true">▾</span>
      </button>
      {open && (
        <div
          id={menuId}
          role="menu"
          aria-label={t('web.points.verify_depth.menu', { id: pointId })}
          className="card absolute top-full left-0 z-20 mt-1 grid w-72 gap-0.5 p-1 shadow-lg"
        >
          {DEPTHS.map((depth) => (
            <button
              key={depth}
              type="button"
              role="menuitem"
              className="rounded px-2 py-1.5 text-left text-xs hover:bg-stone-100 focus:bg-stone-100 focus:outline-none dark:hover:bg-stone-800 dark:focus:bg-stone-800"
              onClick={() => {
                setOpen(false);
                onPick(depth);
              }}
            >
              <span className="block font-medium">{t('web.points.verify_depth.item', { depth: t(`web.explore.depth.${depth}`) })}</span>
              <span className="muted block">{t(`web.explore.depth_hint.${depth}`)}</span>
            </button>
          ))}
        </div>
      )}
    </span>
  );
}
