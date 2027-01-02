import { useCallback, useEffect, useRef, useState, useSyncExternalStore } from 'react';
import type { PlanContent, PlanPage } from '@orange/sdk';
import type { PlanWrites } from '../../api/planHooks';
import { authStore } from '../../auth/authStore';
import { formField, formOf, planOf, planProblems, problemText, samePlan, type PlanFormState, type PlanProblem } from '../../lib/plan';
import { useT } from '../../i18n/useT';
import { isPassingError, isStaleConflict } from '../ui';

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
  const { t, label } = useT();
  const [form, setForm] = useState<PlanFormState>(() => formOf(startOf(view)));
  /** `before`: the number that the last save of this page replaced; a view with it is only late. */
  const [base, setBase] = useState(() => ({ plan: startOf(view), seq: view.draft_seq, before: view.draft_seq }));
  const [state, setState] = useState<'idle' | 'saving' | 'failed' | 'conflict'>('idle');
  const [failure, setFailure] = useState<unknown>(null);
  const [marks, setMarks] = useState<Marks>({});
  /** `lost`: what was sent without an answer. The server may have it all the same. */
  const live = useRef<{ form: PlanFormState; base: typeof base; view: PlanPage; conflict: boolean; lost: PlanContent | null }>({ form, base, view, conflict: false, lost: null });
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
    live.current.base = { plan, seq, before: live.current.base.seq };
    live.current.lost = null;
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
      if (isPassingError(error)) live.current.lost = plan;
      setState(live.current.conflict ? 'conflict' : 'failed');
      setFailure(error);
      const text = (p: PlanProblem) => (p.code === 'seeds' ? t('web.plan.form.seeds_problem') : problemText({ label }, p));
      const refused = planProblems(error).map((p) => [p.code === 'too_many' ? p.field : formField(sent, p.field), { text: text(p), needed: false }] as const);
      setMarks((now) => ({ ...now, ...Object.fromEntries(refused) }));
      return null;
    } finally {
      running.current = null;
    }
  }, [t, label, rebase, stopTimers, writes]);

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
      setState('idle');
      rebase(startOf(theirs), theirs.draft_seq);
      return save();
    },
    [rebase, save],
  );

  useEffect(() => {
    if (state === 'saving' || view.draft_seq === base.seq || view.draft_seq === base.before) return;
    const { lost } = live.current;
    if (lost && view.draft && samePlan(view.draft, lost)) {
      // it was this page: the text was saved, only the answer got lost
      live.current.conflict = false;
      rebase(view.draft, view.draft_seq);
      setState('idle');
      setFailure(null);
      void save(); // what was typed since
    } else if (!dirty) load(view); // saved or locked elsewhere while nothing was changed here
    else {
      live.current.conflict = true;
      setState('conflict');
    }
  }, [view, base, dirty, state, load, rebase, save]);

  // no connection, or the login ended: the text goes out as soon as it can, also while nobody types;
  // at once after a sign-in, else after a longer wait each time
  const session = useSyncExternalStore(authStore.subscribe, () => authStore.session);
  const tried = useRef({ session, wait: 0 });
  useEffect(() => {
    if (state === 'idle') tried.current.wait = 0;
    if (state !== 'failed' || view.archived || planProblems(failure).length) return;
    const last = tried.current;
    const wait = last.session === session ? Math.min(last.wait * 2 || WHILE_TYPING_MS, WHILE_TYPING_MS * 16) : 0;
    tried.current = { session, wait };
    const timer = setTimeout(() => void save(), wait);
    return () => clearTimeout(timer);
  }, [state, failure, view.archived, session, save]);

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
