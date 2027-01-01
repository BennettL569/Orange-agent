import { useCallback, useEffect, useRef, useState } from 'react';
import type { PlanContent, PlanPage } from '@orange/sdk';
import type { PlanWrites } from '../../api/planHooks';
import { formField, formOf, planOf, planProblems, problemText, samePlan, type PlanFormState } from '../../lib/plan';
import { useT } from '../../i18n/useT';
import { isStaleConflict } from '../ui';

/** Save this long after a field was left. */
export const AFTER_FIELD_MS = 3_000;
/** While somebody types on, save at most this often. */
export const WHILE_TYPING_MS = 60_000;

/** What the form starts with: the draft, else what the card says, else the version in force. */
const startOf = (v: PlanPage): PlanContent => v.draft ?? v.prefill ?? v.current!.plan;

/** What is wrong with a field: needed for the lock, or refused by the server. */
export type Marks = Record<string, { text: string; needed: boolean }>;

/**
 * The form of a plan that saves itself. `base` is the draft the text was written from: another number on
 * the server means that somebody else saved in between, and then the text stays and nothing is overwritten.
 */
export function usePlanDraft(view: PlanPage, writes: PlanWrites) {
  const { label } = useT();
  const [form, setForm] = useState<PlanFormState>(() => formOf(startOf(view)));
  const [base, setBase] = useState(() => ({ plan: startOf(view), seq: view.draft_seq }));
  const [state, setState] = useState<'idle' | 'saving' | 'failed' | 'conflict'>('idle');
  const [failure, setFailure] = useState<unknown>(null);
  const [marks, setMarks] = useState<Marks>({});
  const live = useRef({ form, base, view, conflict: false });
  const running = useRef<Promise<unknown> | null>(null);
  const timers = useRef<{ field?: ReturnType<typeof setTimeout>; typing?: ReturnType<typeof setTimeout> }>({});
  const dirty = !samePlan(planOf(form), base.plan);

  useEffect(() => {
    live.current.view = view;
  }, [view]);

  const show = useCallback((next: PlanFormState) => {
    live.current.form = next;
    setForm(next);
  }, []);
  const rebase = useCallback((plan: PlanContent, seq: number) => {
    live.current.base = { plan, seq };
    setBase(live.current.base);
  }, []);
  const stopTimers = useCallback(() => {
    clearTimeout(timers.current.field);
    clearTimeout(timers.current.typing);
    timers.current = {};
  }, []);
  useEffect(() => stopTimers, [stopTimers]);

  /** The view that holds the text on the page, or `null` when it could not be saved. Sends nothing when nothing changed. */
  const save = useCallback(async (): Promise<PlanPage | null> => {
    stopTimers();
    while (running.current) await running.current;
    const sent = live.current.form;
    const plan = planOf(sent);
    if (samePlan(plan, live.current.base.plan)) return live.current.view;
    if (live.current.conflict) return null;
    setState('saving');
    const task = writes.save(plan, () => live.current.base.seq);
    running.current = task.catch(() => undefined);
    try {
      const saved = await task;
      rebase(plan, saved.draft_seq);
      setState('idle');
      setFailure(null);
      setMarks((now) => Object.fromEntries(Object.entries(now).filter(([, m]) => m.needed)));
      return saved;
    } catch (error) {
      live.current.conflict = isStaleConflict(error);
      setState(live.current.conflict ? 'conflict' : 'failed');
      setFailure(error);
      const refused = planProblems(error).map((p) => [p.code === 'too_many' ? p.field : formField(sent, p.field), { text: problemText({ label }, p), needed: false }] as const);
      setMarks((now) => ({ ...now, ...Object.fromEntries(refused) }));
      return null;
    } finally {
      running.current = null;
    }
  }, [label, rebase, stopTimers, writes]);

  /** Show what is saved now, in place of the text on the page. */
  const load = useCallback(
    (from: PlanPage) => {
      stopTimers();
      live.current.conflict = false;
      const plan = startOf(from);
      rebase(plan, from.draft_seq);
      show(formOf(plan));
      setState('idle');
      setFailure(null);
      setMarks({});
    },
    [rebase, show, stopTimers],
  );

  /** The text on the page goes over what was saved elsewhere. */
  const saveOver = useCallback(
    (theirs: PlanPage) => {
      live.current.conflict = false;
      rebase(startOf(theirs), theirs.draft_seq);
      return save();
    },
    [rebase, save],
  );

  // saved elsewhere while nothing was changed here
  useEffect(() => {
    if (view.draft_seq !== base.seq && !dirty && !running.current) load(view);
  }, [view, base.seq, dirty, load]);

  const edit = useCallback(
    (next: PlanFormState, field: string) => {
      show(next);
      setMarks(({ [field]: _gone, ...rest }) => rest);
      timers.current.typing ??= setTimeout(() => void save(), WHILE_TYPING_MS);
    },
    [save, show],
  );
  const left = useCallback(() => {
    clearTimeout(timers.current.field);
    timers.current.field = setTimeout(() => void save(), AFTER_FIELD_MS);
  }, [save]);

  return { form, marks, setMarks, dirty, state, failure, save, saveOver, load, edit, left };
}
