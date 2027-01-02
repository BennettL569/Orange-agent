import { useEffect, useId, useRef, useState, type ReactNode } from 'react';
import { Link, useBeforeUnload, useBlocker } from 'react-router';
import type { PlanPage, WorkspaceId } from '@orange/sdk';
import type { PlanWrites } from '../../api/planHooks';
import { useT } from '../../i18n/useT';
import { countText, fieldsText, formField, listed, newRow, planOf, planProblems, sentences, targetText, type PlanList, type PlanRow, type PlanText } from '../../lib/plan';
import { Badge, Dialog, Section, TONE_CLASSES, useErrorText } from '../ui';
import { useVenueName } from '../venueNames';
import { useToast } from '../Toasts';
import { LockDialog } from './LockDialog';
import { usePlanDraft } from './usePlanDraft';

/** A plan can be locked without these. */
const OPTIONAL: ReadonlySet<string> = new Set(['ablations', 'steps', 'budget', 'limits']);
const CARD_TEXTS = ['hypothesis', 'method', 'mve_plan', 'upgrade_experiment', 'success', 'stop'] as const;

/** Write the plan: the draft saves itself, and locking it is the only step that asks. */
export function PlanForm({
  ws,
  view,
  writes,
  refetch,
  closed,
  onUnsaved,
  onClose,
}: {
  ws: WorkspaceId;
  view: PlanPage;
  writes: PlanWrites;
  refetch: () => Promise<PlanPage | undefined>;
  /** The plan cannot be changed any more since the form was opened: archived, or the project can only be read. */
  closed: boolean;
  /** Whether the form holds text that is not saved. */
  onUnsaved: (unsaved: boolean) => void;
  /** Back to the plan in force: locked, or the draft is discarded. */
  onClose: () => void;
}) {
  const tr = useT();
  const { t, label, formatDate } = tr;
  const toast = useToast();
  const errorText = useErrorText();
  const draft = usePlanDraft(view, writes);
  const { form, marks, save } = draft;
  useEffect(() => {
    onUnsaved(draft.dirty);
  });
  const venueName = useVenueName(ws);
  const [fromCard] = useState(() => new Set(view.prefill_from));
  const [touched, setTouched] = useState<ReadonlySet<string>>(new Set());
  const [usedBefore, setUsedBefore] = useState<ReadonlySet<number>>(new Set());
  const [more, setMore] = useState(false);
  const [locking, setLocking] = useState(false);
  const [discarding, setDiscarding] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const ids = useId();
  const focusNext = useRef<string | null>(null);
  /** Locks that were stopped by refused entries. */
  const [refused, setRefused] = useState(0);
  const formBox = useRef<HTMLFormElement>(null);
  const plan = planOf(form);

  useEffect(() => {
    if (focusNext.current === null) return;
    document.getElementById(`${ids}-${focusNext.current}`)?.focus();
    focusNext.current = null;
  });

  useEffect(() => {
    if (refused) formBox.current?.querySelector<HTMLElement>('[aria-invalid="true"]')?.focus();
  }, [refused]);

  // leaving the page saves first, and asks only when that failed
  const blocker = useBlocker(draft.dirty);
  const blocked = blocker.state === 'blocked' ? blocker : null;
  const asked = useRef<typeof blocked>(null);
  useEffect(() => {
    if (blocked === null || asked.current?.location === blocked.location) return;
    asked.current = blocked;
    void save().then((saved) => saved && blocked.proceed());
  }, [blocked, save]);
  useEffect(() => {
    const hidden = () => {
      if (document.visibilityState === 'hidden') void save();
    };
    document.addEventListener('visibilitychange', hidden);
    return () => document.removeEventListener('visibilitychange', hidden);
  }, [save]);
  useBeforeUnload((e) => {
    if (!draft.dirty) return;
    void save();
    e.preventDefault();
  });

  const edit = (next: Partial<typeof form>, field: string) => {
    setTouched((now) => new Set(now).add(field.split('.')[0]!));
    draft.edit({ ...form, ...next }, field);
  };
  const editRow = (list: PlanList, row: PlanRow, next: Partial<PlanRow>) =>
    edit({ [list]: form[list].map((r) => (r.id === row.id ? { ...r, ...next } : r)) }, `${list}.${row.id}.${Object.keys(next)[0]}`);
  const addRow = (list: PlanList) => {
    const row = newRow();
    focusNext.current = `${list}.${row.id}.name`;
    edit({ [list]: [...form[list], row] }, list);
  };
  const removeRow = (list: PlanList, row: PlanRow) => {
    const rest = form[list].filter((r) => r.id !== row.id);
    focusNext.current = `${list}-add`;
    edit({ [list]: rest.length || list === 'ablations' ? rest : [newRow()] }, list);
    draft.left();
  };
  /** The direction a name had before is offered with the name, and the page says so. */
  const offerDirection = (row: PlanRow) => {
    const known = view.suggest.metrics.find((m) => m.name === row.name.trim());
    if (row.better !== null || !known?.better) return;
    editRow('metrics', row, { better: known.better });
    setUsedBefore((now) => new Set(now).add(row.id));
  };

  const lock = async () => {
    setFailure(null);
    const saved = await save();
    if (!saved) return setRefused(refused + 1);
    if (!saved.missing.length) return setLocking(true);
    const fields = saved.missing.map((path) => formField(form, path));
    draft.setMarks((now) => ({ ...now, ...Object.fromEntries(fields.map((f) => [f, { text: t('web.plan.form.needed'), needed: true }])) }));
    focusNext.current = fields[0]!;
  };
  const discard = async () => {
    setFailure(null);
    try {
      draft.load(await writes.save(null, () => view.draft_seq));
      setDiscarding(false);
      toast.push({ kind: 'success', message: t('web.plan.discard.done') });
      if (view.versions.length) onClose();
    } catch (error) {
      setDiscarding(false);
      setFailure(error);
    }
  };

  const mark = (field: string) => marks[field]?.text;
  const isFromCard = (field: PlanText | 'datasets') => {
    const { card } = view;
    const text = form[field as PlanText];
    if (field === 'datasets' || field === 'budget') return fromCard.has(field) && !touched.has(field);
    const source = { hypothesis: [card.hypothesis], steps: [card.mve_plan, card.upgrade_experiment], success: [card.success], stop: [card.stop], limits: [] }[field];
    return text.trim() !== '' && source.some((s) => s.trim() === text.trim());
  };
  const tag = (field: PlanText | 'datasets') => isFromCard(field) && <Badge tone="info">{t('web.plan.form.from_card')}</Badge>;
  const need = (field: PlanText | PlanList | 'seeds') => <span className="muted font-sans text-xs font-normal tracking-normal normal-case">{t(OPTIONAL.has(field) ? 'web.plan.form.optional' : 'web.plan.form.required')}</span>;
  const textField = (field: PlanText, hint?: string) => (
    <Entry id={`${ids}-${field}`} label={label(`plans.field.${field}`)} tag={<>{need(field)}{tag(field)}</>} hint={hint} mark={mark(field)}>
      {(props) => <textarea {...props} className="input field-sizing-content min-h-16" rows={field === 'steps' ? 4 : 2} value={form[field]} onChange={(e) => edit({ [field]: e.target.value }, field)} />}
    </Entry>
  );
  const nameOf = (list: PlanList) => label(list === 'datasets' ? 'web.plan.form.datasets' : `plans.field.${list}`);
  const rows = (list: PlanList, hints: { top?: string; note?: string } = {}) => (
    <fieldset className="grid min-w-0 gap-2">
      <legend className="label">
        {nameOf(list)} {need(list)} {list === 'datasets' && tag('datasets')}
      </legend>
      {hints.top && <p className="muted text-xs">{hints.top}</p>}
      {mark(list) && <Mark>{mark(list)}</Mark>}
      {form[list].map((row, n) => {
        const key = `${list}.${row.id}`;
        const what = (part: string) => t('web.plan.entry_part', { item: listed(tr, [nameOf(list), t('web.plan.entry', { n: n + 1 })]), part });
        return (
          <div key={row.id} className="grid min-w-0 grid-cols-[minmax(0,1fr)_auto] items-start gap-2 sm:flex" data-testid={`plan-${list}-row`}>
            <Entry id={`${ids}-${key}.name`} mark={mark(`${key}.name`)} className="col-start-1 sm:flex-2">
              {(props) => (
                <input
                  {...props}
                  className="input"
                  aria-label={what(t('plans.field.name'))}
                  placeholder={t('plans.field.name')}
                  list={list === 'ablations' ? undefined : `${ids}-known-${list}`}
                  value={row.name}
                  onChange={(e) => editRow(list, row, { name: e.target.value })}
                  onBlur={list === 'metrics' ? () => offerDirection(row) : undefined}
                />
              )}
            </Entry>
            {list === 'metrics' && (
              <Entry id={`${ids}-${key}.better`} mark={mark(`${key}.better`)} hint={usedBefore.has(row.id) ? t('web.plan.form.used_before') : undefined} className="col-start-1 sm:flex-1">
                {(props) => (
                  <select {...props} className="input" aria-label={what(t('plans.field.better'))} value={row.better ?? ''} onChange={(e) => {
                    setUsedBefore((now) => new Set([...now].filter((id) => id !== row.id)));
                    editRow(list, row, { better: (e.target.value || null) as PlanRow['better'] });
                  }}>
                    <option value="">{t('web.plan.form.better')}</option>
                    <option value="higher">{t('plans.sheet.higher')}</option>
                    <option value="lower">{t('plans.sheet.lower')}</option>
                  </select>
                )}
              </Entry>
            )}
            <Entry id={`${ids}-${key}.note`} mark={mark(`${key}.note`)} className="col-start-1 sm:flex-2">
              {(props) => <input {...props} className="input" aria-label={what(t('plans.field.note'))} placeholder={hints.note ?? t('plans.field.note')} value={row.note} onChange={(e) => editRow(list, row, { note: e.target.value })} />}
            </Entry>
            <button type="button" className="btn btn-sm btn-ghost col-start-2 row-start-1 mt-1" aria-label={t('web.plan.form.remove', { name: row.name.trim() || t('web.plan.entry', { n: n + 1 }) })} onClick={() => removeRow(list, row)}>
              ×
            </button>
          </div>
        );
      })}
      <div>
        <button type="button" id={`${ids}-${list}-add`} className="btn btn-sm" onClick={() => addRow(list)}>
          {t(`web.plan.form.add.${list}`)}
        </button>
      </div>
      {list !== 'ablations' && (
        <datalist id={`${ids}-known-${list}`}>
          {(list === 'metrics' ? [...new Set(view.suggest.metrics.map((m) => m.name))] : view.suggest[list]).map((name) => (
            <option key={name} value={name} />
          ))}
        </datalist>
      )}
    </fieldset>
  );

  const target = targetText(tr, view.target, view.target ? venueName(view.target.id) : '', plan);
  const moreOpen = more || form.budget.trim() !== '' || form.limits.trim() !== '';
  const conflict = draft.state === 'conflict';
  const reason = conflict ? t('web.plan.conflict.short') : planProblems(draft.failure).length ? t('web.plan.invalid') : draft.failure ? errorText(draft.failure) : '';

  return (
    <div className="grid grid-cols-1 gap-5">
      <CardBox ws={ws} view={view} hypothesis={form.hypothesis} />
      <Section title={t(view.current ? 'web.plan.form.title_change' : 'web.plan.form.title')}>
        {view.current && <p className="mb-4 text-sm">{t('web.plan.form.in_force', { version: view.current.version })}</p>}
        <form ref={formBox} className="grid min-w-0 gap-4" onSubmit={(e) => e.preventDefault()} onBlur={draft.left} data-testid="plan-form">
          {view.prefill_cut.length > 0 && <Note>{t('web.plan.form.cut', { fields: fieldsText(tr, view.prefill_cut) })}</Note>}
          {textField('hypothesis')}
          {rows('metrics', { top: t('web.plan.form.metrics_hint'), note: t('web.plan.form.metric_note') })}
          {rows('baselines')}
          {rows('datasets')}
          <div>
            <Entry id={`${ids}-seeds`} label={t('web.plan.form.seeds')} tag={need('seeds')} mark={mark('seeds')}>
              {(props) => <input {...props} className="input w-24" inputMode="numeric" value={form.noRandomness ? '' : form.seeds} disabled={form.noRandomness} onChange={(e) => edit({ seeds: e.target.value }, 'seeds')} />}
            </Entry>
            <label className="mt-2 inline-flex items-center gap-2 text-sm">
              <input type="checkbox" checked={form.noRandomness} onChange={(e) => edit({ noRandomness: e.target.checked }, 'seeds')} />
              {t('web.plan.form.no_randomness')}
            </label>
            {form.noRandomness && <p className="muted mt-1 text-xs">{t('web.plan.form.no_randomness_hint')}</p>}
          </div>
          {target.length > 0 && <Note>{sentences(tr, target)}</Note>}
          {rows('ablations')}
          {textField('success')}
          {textField('stop')}
          {textField('steps')}
          <div>
            <button type="button" className="btn btn-sm btn-ghost" aria-expanded={moreOpen} aria-controls={`${ids}-more`} disabled={moreOpen && !more} onClick={() => setMore(!more)}>
              {t('web.plan.form.more')}
            </button>
            <div id={`${ids}-more`} className="mt-2 grid gap-4" hidden={!moreOpen}>
              {textField('budget')}
              {textField('limits')}
            </div>
          </div>
        </form>

        <div className="mt-5 grid gap-3 border-t border-stone-200/70 pt-4 text-sm dark:border-stone-800">
          {countText(tr, plan) && <p data-testid="plan-count">{countText(tr, plan)}</p>}
          <div className="flex flex-wrap items-center gap-2">
            <button type="button" className="btn btn-primary" onClick={() => void lock()} disabled={closed || conflict}>
              {t('web.plan.lock.button')}
            </button>
            {view.versions.length > 0 && (
              <button type="button" className="btn" onClick={onClose}>
                {t('web.plan.form.back')}
              </button>
            )}
            {view.draft && (
              <button type="button" className="btn" onClick={() => setDiscarding(true)} disabled={closed}>
                {t('web.plan.discard.button')}
              </button>
            )}
            <span role="status" className="muted" data-testid="plan-saved">
              {draft.state === 'saving'
                ? t('web.plan.saving')
                : draft.state !== 'idle'
                  ? t('web.plan.not_saved', { reason })
                  : draft.dirty
                    ? t('web.plan.not_saved_yet')
                    : view.draft_saved_at && t('web.plan.saved', { time: formatDate(view.draft_saved_at, savedFormat(view.draft_saved_at)) })}
            </span>
            {draft.dirty && !conflict && draft.state !== 'saving' && (
              <button type="button" className="btn btn-sm" onClick={() => void save()}>
                {t('web.plan.save_now')}
              </button>
            )}
          </div>
          {conflict && (
            <div role="alert" className={`grid gap-2 rounded-md border px-3 py-2 ${TONE_CLASSES.warning}`} data-testid="plan-conflict">
              <p>{t('web.plan.conflict.text')}</p>
              <div className="flex flex-wrap gap-2">
                <button type="button" className="btn btn-sm" onClick={() => void refetch().then((now) => now && draft.load(now))}>
                  {t('web.plan.conflict.load')}
                </button>
                <button type="button" className="btn btn-sm" onClick={() => void refetch().then((now) => now && draft.saveOver(now))}>
                  {t('web.plan.conflict.keep')}
                </button>
              </div>
            </div>
          )}
          {closed && draft.dirty && !conflict && <p role="alert" className={`rounded-md border px-3 py-2 ${TONE_CLASSES.warning}`}>{t('web.plan.form.closed')}</p>}
          {failure !== null && <p role="alert" className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>{errorText(failure)}</p>}
        </div>
      </Section>

      {locking && <LockDialog ws={ws} pid={view.point_id} writes={writes} onClose={() => setLocking(false)} onLocked={onClose} />}
      {discarding && (
        <Dialog
          open
          title={t('web.plan.discard.title')}
          onClose={() => setDiscarding(false)}
          footer={
            <>
              <button type="button" className="btn" onClick={() => setDiscarding(false)}>{t('common.cancel')}</button>
              <button type="button" className="btn btn-danger" onClick={() => void discard()}>{t('web.plan.discard.button')}</button>
            </>
          }
        >
          <p className="text-sm">{t(view.versions.length ? 'web.plan.discard.to_version' : 'web.plan.discard.to_card', { version: view.versions.length })}</p>
        </Dialog>
      )}
      {blocked && (draft.state === 'failed' || conflict) && (
        <Dialog
          open
          title={t('web.plan.leave.title')}
          onClose={() => blocked.reset()}
          footer={
            <>
              <button type="button" className="btn" onClick={() => blocked.reset()}>{t('web.plan.leave.stay')}</button>
              <button type="button" className="btn btn-danger" onClick={() => blocked.proceed()}>{t('web.plan.leave.leave')}</button>
            </>
          }
        >
          <p className="text-sm">{t('web.plan.not_saved', { reason })}</p>
        </Dialog>
      )}
    </div>
  );
}

/** A time of today without its date. */
const savedFormat = (at: string) =>
  new Date(at).toDateString() === new Date().toDateString() ? ({ hour: '2-digit', minute: '2-digit' } as const) : undefined;

const Note = ({ children }: { children: ReactNode }) => <p className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.info}`}>{children}</p>;
const Mark = ({ id, children }: { id?: string; children: ReactNode }) => (
  <p id={id} className="mt-1 text-xs text-red-700 dark:text-red-300">
    {children}
  </p>
);

interface EntryProps {
  id: string;
  'aria-invalid'?: boolean;
  'aria-describedby'?: string;
}

/** One field: label, where the text comes from, what is wrong with it. */
function Entry({ id, label, tag, hint, mark, className = '', children }: { id: string; label?: string; tag?: ReactNode; hint?: string; mark?: string; className?: string; children: (props: EntryProps) => ReactNode }) {
  const about = [hint && `${id}-hint`, mark && `${id}-mark`].filter(Boolean).join(' ');
  return (
    <div className={`min-w-0 ${className}`}>
      {label && (
        <div className="mb-1 flex flex-wrap items-center gap-2">
          <label className="label mb-0" htmlFor={id}>
            {label}
          </label>
          {tag}
        </div>
      )}
      {children({ id, ...(mark ? { 'aria-invalid': true } : {}), ...(about ? { 'aria-describedby': about } : {}) })}
      {hint && (
        <p id={`${id}-hint`} className="muted mt-1 text-xs">
          {hint}
        </p>
      )}
      {mark && <Mark id={`${id}-mark`}>{mark}</Mark>}
    </div>
  );
}

/** What the card of the point says about the test: to copy from, not to edit. */
function CardBox({ ws, view, hypothesis }: { ws: WorkspaceId; view: PlanPage; hypothesis: string }) {
  const { t, label } = useT();
  const toast = useToast();
  const { card } = view;
  const texts = CARD_TEXTS.filter((k) => card[k].trim() && (k !== 'hypothesis' || card[k].trim() !== hypothesis.trim()));
  const nameOf = (k: (typeof CARD_TEXTS)[number]) => label(k === 'mve_plan' || k === 'upgrade_experiment' ? `web.point.validation.${k}` : k === 'success' ? 'web.point.validation.success_threshold' : k === 'stop' ? 'web.point.validation.kill_criteria' : `plans.field.${k}`);
  return (
    <details open className="card min-w-0 p-4 sm:p-5" data-testid="plan-card">
      <summary className="cursor-pointer font-serif text-lg">{t('web.plan.card.title')}</summary>
      <div className="mt-3 grid gap-3 text-sm">
        {texts.length === 0 && <p className="muted">{t('web.plan.card.empty')}</p>}
        {texts.map((k) => (
          <div key={k}>
            <div className="flex flex-wrap items-center gap-2">
              <span className="label mb-0">{nameOf(k)}</span>
              <button
                type="button"
                className="btn btn-sm btn-ghost"
                aria-label={t('web.plan.card.copy_aria', { field: nameOf(k) })}
                onClick={() => void navigator.clipboard.writeText(card[k]).then(() => toast.push({ kind: 'success', message: t('web.plan.card.copied', { field: nameOf(k) }) }))}
              >
                {t('web.plan.card.copy')}
              </button>
            </div>
            <p className="leading-relaxed whitespace-pre-line [overflow-wrap:anywhere]">{card[k]}</p>
          </div>
        ))}
        <p>
          <Link to={`/w/${encodeURIComponent(ws)}/points/${view.point_id}`} target="_blank" rel="noopener">
            {t('web.plan.card.open')}
          </Link>
        </p>
      </div>
    </details>
  );
}
