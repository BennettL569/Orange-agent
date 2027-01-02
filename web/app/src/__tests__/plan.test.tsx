import { act, cleanup, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { OrangeEvent, PlanContent } from '@orange/sdk';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { hasName, spreadText } from '../lib/plan';
import { createMockBackend, type MockBackend } from '../mocks/backend';
import { addResults, addRun, changeView, holdAnswer, lockPlan, PLAN } from '../test/plans';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

const PAGE = wsPath('/points/P0006/plan');
const PLAN_PATH = /\/points\/P0006\/plan$/;
const puts = (backend: MockBackend) => requestsTo(backend, 'PUT', PLAN_PATH).map((r) => r.body as { plan: PlanContent | null; draft_seq: number });
const matches = (backend: MockBackend) => requestsTo(backend, 'POST', /\/plan\/match$/).map((r) => r.body);
const field = (name: string) => screen.findByLabelText(name) as Promise<HTMLTextAreaElement>;
const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement;
const text = async (testId: string) => (await screen.findByTestId(testId)).textContent;
const isOpen = (testId: string) => (screen.getByTestId(testId) as HTMLDetailsElement).open;

/** A card that says everything about the test, as exploration writes it. */
function fullCard(backend: MockBackend) {
  const point = backend.state.points.find((p) => p.id === 'P0006')!;
  Object.assign(point, { hypothesis: 'It works on any mesh.', method: 'A neural operator.' });
  Object.assign(point.validation, { mve_plan: 'Train on three plates.', success_threshold: '', kill_criteria: '' });
  Object.assign(point.resources, { datasets: ['Plate A'], compute: '40 GPU hours' });
  return point;
}

/** A complete draft that somebody saved before. */
function draft(backend: MockBackend, plan: Partial<PlanContent> = {}) {
  backend.state.plans.plans.P0006 = { draft: { ...PLAN, ...plan }, draftAt: '2026-12-02T08:00:00Z', draftSeq: 3, planSeq: 0, versions: [], runs: {}, values: {}, verdict: null };
}

/** Somebody else saves, without an event on this page. */
function savedElsewhere(backend: MockBackend, plan: Partial<PlanContent>) {
  const kept = backend.state.plans.plans.P0006!;
  kept.draft = { ...kept.draft!, ...plan };
  kept.draftSeq += 1;
}

afterEach(() => {
  vi.useRealTimers();
  localStorage.removeItem(LOCALE_STORAGE_KEY);
});

// the same pairs as in packages/orange-core/tests/plans/test_service.py
it.each([
  ['CIFAR-100', 'cifar_100', true], ['CIFAR-100', 'CIFAR100', true], ['peak memory', 'Peak_Memory', true], ['Dense transformer', 'dense-TRANSFORMER', true], ['攻角 -5°', '攻角-5°', true],
  ['稀疏-注意力', '稀疏 注意力', true], ['x²', 'x2', true], ['攻角 -5°', '攻角 5°', false], ['T = -10 C', 'T = 10 C', false], ['lr 1e-4', 'lr 1e4', false],
  ['mesh 1-10', 'mesh 11-0', false], ['CIFAR-10', 'CIFAR-1 0', false], ['C', 'C++', false],
])('compares names as the server does: %s, %s', (a, b, same) => expect([hasName([a], b), hasName([b], a)]).toEqual([same, same]));

describe('experiment plan: the form', () => {
  it('shows what the card says, fills in what it can and opens a fold that holds text', async () => {
    const backend = createMockBackend();
    fullCard(backend);
    renderApp(PAGE, { backend });
    const card = await screen.findByTestId('plan-card');
    expect((card as HTMLDetailsElement).open).toBe(true);
    expect(card.textContent).toContain('A neural operator.');
    expect(card.textContent).toContain('Train on three plates.');
    expect(screen.getByText('Orange never runs the experiment. You, or somebody you hand this to, carries it out.')).toBeTruthy();
    expect((await field('Hypothesis')).value).toBe('It works on any mesh.');
    expect((await field('What to do')).value).toBe('Train on three plates.');
    expect((await field('Datasets or test cases, entry 1: Name')).value).toBe('Plate A');
    // never guessed
    expect((await field('Metrics, entry 1: Name')).value).toBe('');
    expect((await field('Metrics, entry 1: Better when higher or lower')).value).toBe('');
    // nothing that would be locked is hidden
    const budget = await field('Budget');
    expect(budget.value).toBe('40 GPU hours');
    expect(budget.closest('[hidden]')).toBeNull();
    expect(screen.getAllByText('from the card')).toHaveLength(4);
  });

  it('marks what is needed and what may stay empty', async () => {
    renderApp(PAGE, { backend: createMockBackend() });
    const mark = async (name: string) => (await field(name)).closest('div')!.textContent;
    for (const name of ['Hypothesis', 'Random seeds per method and dataset', 'What counts as success', 'When to stop']) expect(await mark(name)).toContain('needed');
    for (const name of ['What to do', 'Budget', 'What the result will not show']) expect(await mark(name)).toContain('optional');
    const groups = ['Metrics', 'Baselines', 'Datasets or test cases', 'Ablations'].map((name) => screen.getByRole('group', { name: new RegExp(`^${name}`) }).querySelector('legend')!.textContent);
    expect(groups).toEqual(['Metrics needed ', 'Baselines needed ', 'Datasets or test cases needed ', 'Ablations optional ']);
  });

  it('keeps the fold closed when it holds nothing, and drops the tag of an edited text', async () => {
    const backend = createMockBackend();
    Object.assign(fullCard(backend).resources, { compute: '' });
    const { user } = renderApp(PAGE, { backend });
    expect((await field('Budget')).closest('[hidden]')).not.toBeNull();
    expect(screen.getAllByText('from the card')).toHaveLength(3);
    await user.type(await field('Hypothesis'), ' Even so.');
    expect(screen.getAllByText('from the card')).toHaveLength(2);
  });

  it('goes to the first missing field and names all of them before anything can be locked', async () => {
    const backend = createMockBackend();
    fullCard(backend);
    const { user } = renderApp(PAGE, { backend });
    await screen.findByTestId('plan-form');
    await user.click(button('Lock the plan…'));
    await waitFor(() => expect(document.activeElement?.getAttribute('aria-label')).toBe('Metrics, entry 1: Name'));
    // metrics, baselines, success, stop
    expect(screen.getAllByText('Needed before you can lock the plan')).toHaveLength(4);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(puts(backend)).toHaveLength(0); // nothing was changed
    await user.type(await field('Metrics, entry 1: Name'), 'accuracy');
    expect(screen.getAllByText('Needed before you can lock the plan')).toHaveLength(3);
  });

  it('saves 3 s after a field is left, not again without a change, and again after one', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const backend = createMockBackend();
    draft(backend);
    renderApp(PAGE, { backend });
    const stop = await field('When to stop');
    fireEvent.change(stop, { target: { value: 'After three weeks.' } });
    expect(await text('plan-saved')).toBe('Not saved yet');
    fireEvent.blur(stop);
    await act(() => vi.advanceTimersByTimeAsync(2_500));
    expect(puts(backend)).toHaveLength(0);
    await act(() => vi.advanceTimersByTimeAsync(1_000));
    expect(puts(backend)).toHaveLength(1);
    expect(puts(backend)[0]).toMatchObject({ plan: { stop: 'After three weeks.', success: PLAN.success }, draft_seq: 3 });
    await waitFor(async () => expect(await text('plan-saved')).toMatch(/^Saved /));

    fireEvent.blur(stop);
    await act(() => vi.advanceTimersByTimeAsync(70_000));
    expect(puts(backend)).toHaveLength(1);

    fireEvent.change(stop, { target: { value: 'After four weeks.' } });
    fireEvent.blur(stop);
    await act(() => vi.advanceTimersByTimeAsync(3_500));
    expect(puts(backend)).toHaveLength(2);
    // written from the draft that was just saved, so it is no conflict
    expect(puts(backend)[1]!.draft_seq).toBe(backend.state.plans.plans.P0006!.draftSeq - 1);
    expect(screen.queryByTestId('plan-conflict')).toBeNull();
  });

  it('does not conflict with itself when somebody types on while a save is under way', async () => {
    const backend = createMockBackend();
    draft(backend);
    let answer!: () => void;
    const gate = new Promise<void>((resolve) => { answer = resolve; });
    const { fetch } = backend;
    backend.fetch = async (input, init) => {
      const response = await fetch(input, init);
      if (init?.method === 'PUT' && puts(backend).length === 1) await gate;
      return response;
    };
    const { user } = renderApp(PAGE, { backend });
    const stop = await field('When to stop');
    await user.type(stop, ' One.');
    await user.click(button('Save now'));
    expect(await text('plan-saved')).toBe('Saving…');
    await user.type(stop, ' Two.');
    await act(async () => answer());
    await user.click(await screen.findByRole('button', { name: 'Save now' }));
    await waitFor(() => expect(backend.state.plans.plans.P0006!.draft!.stop).toBe('After two weeks. One. Two.'));
    expect(stop.value).toBe('After two weeks. One. Two.');
    expect(screen.queryByTestId('plan-conflict')).toBeNull();
  });

  it('saves once a minute while somebody types on in one field', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const backend = createMockBackend();
    draft(backend);
    renderApp(PAGE, { backend });
    const stop = await field('When to stop');
    for (let n = 1; n <= 10; n += 1) {
      fireEvent.change(stop, { target: { value: `After ${n} weeks.` } });
      await act(() => vi.advanceTimersByTimeAsync(10_000));
    }
    expect(puts(backend)).toHaveLength(1);
  });

  it('saves before the page is left, and asks when that fails', async () => {
    const backend = createMockBackend();
    draft(backend);
    const { user, router } = renderApp(PAGE, { backend });
    await user.type(await field('When to stop'), ' Or earlier.');
    await user.click(screen.getByRole('link', { name: /^← P0006/ }));
    await waitFor(() => expect(router.state.location.pathname).toBe(wsPath('/points/P0006')));
    expect(backend.state.plans.plans.P0006!.draft!.stop).toBe('After two weeks. Or earlier.');

    await act(() => router.navigate(PAGE));
    await user.type(await field('When to stop'), ' Really.');
    backend.failNext('PUT', PLAN_PATH, 500, 'internal', 'boom');
    await user.click(screen.getByRole('link', { name: /^← P0006/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Your last changes are not saved' });
    expect(router.state.location.pathname).toBe(PAGE);
    await user.click(within(dialog).getByRole('button', { name: 'Stay here' }));
    expect((await field('When to stop')).value).toBe('After two weeks. Or earlier. Really.');
  });

  it('keeps the text in a conflict and offers the saved version', async () => {
    const backend = createMockBackend();
    draft(backend);
    const { user } = renderApp(PAGE, { backend });
    await user.type(await field('When to stop'), ' Mine.');
    savedElsewhere(backend, { stop: 'Theirs.' });
    await user.click(button('Save now'));
    const box = await screen.findByTestId('plan-conflict');
    expect(box.textContent).toContain('Your text is still here, and nothing was overwritten.');
    expect(await text('plan-saved')).toBe('Not saved. The plan was changed elsewhere in the meantime.');
    expect((await field('When to stop')).value).toBe('After two weeks. Mine.');
    expect(backend.state.plans.plans.P0006!.draft!.stop).toBe('Theirs.');
    await user.click(within(box).getByRole('button', { name: 'Load the saved version' }));
    await waitFor(async () => expect((await field('When to stop')).value).toBe('Theirs.'));
    expect(screen.queryByTestId('plan-conflict')).toBeNull();

    await user.type(await field('When to stop'), ' Mine again.');
    savedElsewhere(backend, { stop: 'Theirs again.' });
    await user.click(button('Save now'));
    await user.click(within(await screen.findByTestId('plan-conflict')).getByRole('button', { name: 'Save my text instead' }));
    await waitFor(() => expect(backend.state.plans.plans.P0006!.draft!.stop).toBe('Theirs. Mine again.'));
  });

  it('marks a refused entry at its field and in its own words', async () => {
    const backend = createMockBackend();
    draft(backend);
    const { user } = renderApp(PAGE, { backend });
    await user.type(await field('When to stop'), '!');
    backend.failNext('PUT', PLAN_PATH, 422, 'plan.invalid', 'the plan has invalid entries', { errors: [{ field: 'metrics.1.name', code: 'too_long', limit: 120 }] });
    await user.click(button('Save now'));
    const name = await field('Metrics, entry 2: Name');
    await waitFor(() => expect(name.getAttribute('aria-invalid')).toBe('true'));
    expect(document.getElementById(name.getAttribute('aria-describedby')!)!.textContent).toContain('120');
    expect(await text('plan-saved')).toBe('Not saved. Some entries need a correction.');
    expect(screen.queryByText(/invalid entries/)).toBeNull();
  });

  it('goes to the entry that stops the lock, and says what to write', async () => {
    const backend = createMockBackend();
    draft(backend);
    const { user } = renderApp(PAGE, { backend });
    const seeds = await field('Random seeds per method and dataset');
    await user.clear(seeds);
    await user.type(seeds, 'three');
    await user.click(button('Lock the plan…'));
    await waitFor(() => expect(document.activeElement).toBe(seeds));
    expect(document.getElementById(seeds.getAttribute('aria-describedby')!.split(' ').at(-1)!)!.textContent).toContain('Write a whole number from 1 to 100, or tick “No randomness”.');
    expect(screen.queryByRole('dialog')).toBeNull();
    // and again, when nothing was corrected
    button('Lock the plan…').focus();
    await user.click(button('Lock the plan…'));
    await waitFor(() => expect(document.activeElement).toBe(seeds));
  });

  it('says which texts of the card were too long for the form', async () => {
    const backend = createMockBackend();
    fullCard(backend);
    changeView(backend, () => ({ prefill_cut: ['steps', 'stop'] }));
    renderApp(PAGE, { backend });
    expect((await screen.findByText(/^The card says more than fits here: /)).textContent).toMatch(/: .+, .+\.$/);
  });

  it('offers the direction that a metric had before, and says so', async () => {
    const backend = createMockBackend();
    fullCard(backend);
    const { user } = renderApp(PAGE, { backend });
    const row = within(await screen.findByTestId('plan-metrics-row'));
    await user.type(await field('Metrics, entry 1: Name'), 'accuracy');
    expect((await field('Metrics, entry 1: Better when higher or lower')).value).toBe('');
    await user.tab();
    expect((await field('Metrics, entry 1: Better when higher or lower')).value).toBe('higher');
    expect(row.getByText('As last used for this name')).toBeTruthy();
  });

  it('counts the results, and says what the target venue expects beyond the plan', async () => {
    const backend = createMockBackend();
    draft(backend);
    backend.state.plans.target = { id: 'ccf-b', name: 'ICLR', E_min: 4, min_seeds: 3, ablation: true };
    const { user } = renderApp(PAGE, { backend });
    expect(await text('plan-count')).toBe('This plan asks for 4 results: 2 methods x 1 dataset x 2 seeds. One run may hold several.');
    expect(screen.getByText(/This plan has no ablation\./).textContent).toMatch(/expects an evidence strength of 4: at least 3 seeds and one ablation\. This plan has 2 seeds\./);
    await user.click(button('Add an ablation'));
    await user.type(await field('Ablations, entry 1: Name'), 'no gate');
    const seeds = await field('Random seeds per method and dataset');
    await user.clear(seeds);
    await user.type(seeds, '3');
    expect(screen.queryByText(/expects evidence/)).toBeNull();
    expect(await text('plan-count')).toContain('7 results');
    await user.click(screen.getByLabelText('No randomness'));
    expect(screen.getByText(/Evidence strength stays at 2 or lower without 3 seeds/)).toBeTruthy();
  });

  it('discards a draft only after a question', async () => {
    const backend = createMockBackend();
    fullCard(backend);
    draft(backend);
    const { user } = renderApp(PAGE, { backend });
    await user.click(await screen.findByRole('button', { name: 'Discard the draft' }));
    expect(puts(backend)).toHaveLength(0);
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Discard the draft' }));
    await waitFor(async () => expect((await field('Hypothesis')).value).toBe('It works on any mesh.'));
    expect(puts(backend)).toEqual([{ plan: null, draft_seq: 3 }]);
  });
});

describe('experiment plan: locking', () => {
  it('shows the whole sheet and both choices for the runs that are there already', async () => {
    const backend = createMockBackend();
    draft(backend);
    addRun(backend, 'R0011', { role: 'method' });
    addRun(backend, 'R0012', {});
    const { user } = renderApp(PAGE, { backend });
    await user.click(await screen.findByRole('button', { name: 'Lock the plan…' }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Lock version 1' }));
    const sheet = await dialog.findByTestId('plan-sheet');
    for (const part of [PLAN.hypothesis, 'accuracy', 'memory', 'CNN', 'Plate A', PLAN.success, PLAN.stop]) expect(sheet.textContent).toContain(part);
    const [leave, count] = dialog.getAllByRole('radio') as HTMLInputElement[];
    expect(leave!.checked).toBe(true);
    expect(leave!.closest('label')!.textContent).toMatch(/^Leave these 2 runs out of the plan\./);
    expect(count!.closest('label')!.textContent).toMatch(/^Count them\./);
    expect(dialog.queryByLabelText('Why does the plan change?')).toBeNull();
    await user.click(count!);
    await user.click(dialog.getByRole('button', { name: 'Lock version 1' }));
    await screen.findByText(/^Version 1, locked/);
    expect(requestsTo(backend, 'POST', /\/plan\/lock$/)[0]!.body).toEqual({ reason: '', count_earlier_runs: true, draft_seq: 3, plan_seq: 0 });
    expect(screen.queryByTestId('plan-form')).toBeNull();
  });

  it('leaves earlier runs out unless asked, and then offers the next stage', async () => {
    const backend = createMockBackend();
    draft(backend);
    Object.assign(backend.state.points.find((p) => p.id === 'P0006')!, { status: 'in_progress', stage: 'planning' });
    addRun(backend, 'R0011', { role: 'method' });
    const { user } = renderApp(PAGE, { backend });
    await user.click(await screen.findByRole('button', { name: 'Lock the plan…' }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Lock version 1' }));
    await user.click(await screen.findByRole('button', { name: 'Move to the stage Experimenting' }));
    await waitFor(() => expect(backend.state.points.find((p) => p.id === 'P0006')!.stage).toBe('experimenting'));
    expect(requestsTo(backend, 'POST', /\/plan\/lock$/)[0]!.body).toMatchObject({ count_earlier_runs: false });
    await waitFor(() => expect(screen.queryByRole('button', { name: 'Move to the stage Experimenting' })).toBeNull());
  });

  it('asks for a reason from version 2 and says which version counts for runs that are there', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    const { user } = renderApp(PAGE, { backend });
    await user.click(await screen.findByRole('button', { name: 'Change the plan' }));
    const seeds = await field('Random seeds per method and dataset');
    await user.clear(seeds);
    await user.type(seeds, '5');
    await user.click(button('Lock the plan…'));
    const dialog = within(await screen.findByRole('dialog', { name: 'Lock version 2' }));
    expect(dialog.getByText(/4 runs are there already: R0011, R0012, R0013, R0014/)).toBeTruthy();
    expect((await dialog.findByTestId('plan-sheet')).textContent).toContain('P0006, draft'); // what would be locked now, not version 1
    expect(dialog.queryAllByRole('radio')).toHaveLength(0);
    const lock = dialog.getByRole('button', { name: 'Lock version 2' }) as HTMLButtonElement;
    expect(lock.disabled).toBe(true);
    await user.type(dialog.getByLabelText('Why does the plan change?'), 'Two seeds scatter.');
    await waitFor(() => expect(lock.disabled).toBe(false));
    await user.click(lock);
    await screen.findByText(/^Version 2, locked/);
    const versions = screen.getByTestId('plan-versions');
    expect(versions.textContent).toContain('Changed: Random seeds');
    expect(versions.textContent).toContain('Reason: Two seeds scatter.');
    await user.click(within(versions).getByRole('link', { name: /^Version 1/, hidden: true }));
    expect(await screen.findByText(/This is version 1\. Version 2 is in force\./)).toBeTruthy();
    await waitFor(async () => expect(await text('plan-sheet')).toContain('v1'));
  });

  it('locks nothing while the sheet is read again', async () => {
    const backend = createMockBackend();
    draft(backend);
    const release = holdAnswer(backend, 'GET', PLAN_PATH, 2);
    const { user, queryClient } = renderApp(PAGE, { backend });
    await user.click(await screen.findByRole('button', { name: 'Lock the plan…' }));
    const dialog = within(await screen.findByRole('dialog'));
    const lock = dialog.getByRole('button', { name: 'Lock version 1' }) as HTMLButtonElement;
    await waitFor(() => expect(lock.disabled).toBe(false));
    act(() => void queryClient.invalidateQueries());
    await waitFor(() => expect(lock.disabled).toBe(true));
    await act(async () => release());
    await waitFor(() => expect(lock.disabled).toBe(false));
  });

  it('locks nothing when the plan changed elsewhere, and keeps the dialog open', async () => {
    const backend = createMockBackend();
    draft(backend);
    const { user } = renderApp(PAGE, { backend });
    await user.click(await screen.findByRole('button', { name: 'Lock the plan…' }));
    const dialog = within(await screen.findByRole('dialog'));
    await dialog.findByTestId('plan-sheet');
    savedElsewhere(backend, { success: 'Something else.' });
    await user.click(dialog.getByRole('button', { name: 'Lock version 1' }));
    expect((await dialog.findByRole('alert')).textContent).toContain('so nothing was locked');
    await waitFor(() => expect(dialog.getByTestId('plan-sheet').textContent).toContain('Something else.'));
    expect(backend.state.plans.plans.P0006!.versions).toHaveLength(0);
  });
});

describe('experiment plan: the results', () => {
  it('calls missing results progress, never "different from the plan"', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addRun(backend, 'R0011', { role: 'method', dataset: 'Plate A' }, { accuracy: 0.91, memory: 4 });
    renderApp(PAGE, { backend });
    expect(await text('plan-progress')).toBe('1 of 4 results in. Still missing: Our method, Plate A: 1 (1 of 2 in); CNN, Plate A: 2 (0 of 2 in).');
    expect(screen.queryByText('Different from the plan')).toBeNull();
    expect(screen.queryByTestId('plan-questions')).toBeNull();
    expect(await text('plan-times')).toMatch(/^Times fit\..*it cannot prove the order\.$/);
  });

  it('shows the numbers with their distance, and takes the verdict only from the user', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    const { user } = renderApp(PAGE, { backend });
    const numbers = await screen.findByTestId('plan-numbers');
    expect(within(numbers).getByRole('columnheader', { name: 'memory (lower is better)' })).toBeTruthy();
    expect(within(numbers).getByRole('row', { name: /^CNN/ }).textContent).toContain('0.900 ± 0.010 (2)our method minus this: +0.02');
    const verdict = within(screen.getByTestId('plan-verdict'));
    expect((verdict.getAllByRole('radio') as HTMLInputElement[]).some((r) => r.checked)).toBe(false);
    await user.click(verdict.getByLabelText('Not reached'));
    await user.type(verdict.getByLabelText('Note (optional)'), 'memory only');
    await user.click(verdict.getByRole('button', { name: 'Save the verdict' }));
    await waitFor(() => expect(backend.state.plans.plans.P0006!.verdict).toMatchObject({ verdict: 'not_reached', note: 'memory only' }));
  });

  it('keeps what was chosen for one metric when the answer for another is saved', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend, { accuracy: 'acc', memory: 'mem' });
    const { user } = renderApp(PAGE, { backend });
    const questions = within(await screen.findByTestId('plan-questions'));
    await user.selectOptions(questions.getByLabelText('Value 1 for accuracy'), 'acc');
    await user.selectOptions(questions.getByLabelText('Value 1 for memory'), 'mem');
    await user.click(questions.getAllByRole('button', { name: 'Save the answer' })[0]!);
    await waitFor(() => expect(questions.queryByLabelText('Value 1 for accuracy')).toBeNull());
    expect((questions.getByLabelText('Value 1 for memory') as HTMLSelectElement).selectedOptions[0]!.text).toBe('mem');
  });

  it('leads from a run without the metric to the place where its name can be said', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    addRun(backend, 'R0015', { role: 'CNN', dataset: 'Plate A' }, { acc: 0.9, memory: 8 });
    backend.state.plans.comparison.P0006 = { deviations: [{ kind: 'metric_absent', runs: ['R0015'], datasets: [], counted: true, metric: 'accuracy', version: null, changed: [], reason: '' }] };
    const { user } = renderApp(PAGE, { backend });
    const deviations = within(await screen.findByTestId('plan-deviations'));
    expect(isOpen('plan-values')).toBe(false);
    await user.click(deviations.getByRole('button', { name: 'Say which value is accuracy' }));
    expect(isOpen('plan-values')).toBe(true);
    const values = within(screen.getByTestId('plan-values'));
    await user.selectOptions(await values.findByLabelText('Value 1 for accuracy'), 'acc');
    await user.click(values.getByRole('button', { name: 'Save the answer' }));
    await waitFor(() => expect(matches(backend)).toHaveLength(1));
    expect(matches(backend)[0]).toMatchObject({ values: { accuracy: [{ name: 'acc' }] } });
  });

  it('says why there is no value to choose from', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    const { questions } = asked('name_open', ['Plate A'], []);
    backend.state.plans.comparison.P0006 = { questions: [{ ...questions[0]!, taken: true }, { ...questions[0]!, metric: 'memory' }] };
    renderApp(PAGE, { backend });
    const box = within(await screen.findByTestId('plan-questions'));
    expect(box.getByText('Every value in these runs already belongs to another planned metric or dataset.')).toBeTruthy();
    expect(box.getByText('There are no values in the metrics files of these runs.')).toBeTruthy();
    expect(box.getAllByRole('button', { name: 'It was not measured' })).toHaveLength(2);
  });

  it('names the folder of a run, and a label that the plan does not have', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addRun(backend, 'R0011', { role: 'dense' }, { accuracy: 0.9, memory: 4 }, { folder: 'seed-7' });
    renderApp(PAGE, { backend });
    const named = 'What are these runs in the plan: R0011 (folder seed-7, its label “dense” is not in the plan)?';
    expect(await text('plan-questions')).toContain(named);
    const row = await text('plan-run-R0011');
    expect(row).toContain('folder seed-7');
    expect(row).toContain('its label “dense” is not in the plan');
  });

  it('shows a mean with as many digits as its spread', () => {
    const tr = { formatNumber: (v: number, o?: Intl.NumberFormatOptions) => new Intl.NumberFormat('en', o).format(v) } as Parameters<typeof spreadText>[0];
    expect(spreadText(tr, 3.979, 0.000707)).toBe('3.97900 ± 0.00071');
    expect(spreadText(tr, 81.234, 1.26)).toBe('81.2 ± 1.3');
    expect(spreadText(tr, 4567.8, 123)).toBe('4,568 ± 123');
    expect(spreadText(tr, 0.9, 0)).toBe('0.9 ± 0');
    expect(spreadText(tr, 0.00000123, 0.00000001)).toBe('0.00000123 ± 0.00000001');
    expect(spreadText(tr, 0.93, null)).toBe('0.93');
  });

  it('asks which value is the planned metric', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend, { accuracy: 'acc', memory: 'memory' });
    const { user } = renderApp(PAGE, { backend });
    const questions = within(await screen.findByTestId('plan-questions'));
    expect(questions.getByText('Which value in the results is the planned metric accuracy (on Plate A)?')).toBeTruthy();
    expect((questions.getByRole('button', { name: 'Save the answer' }) as HTMLButtonElement).disabled).toBe(true);
    await user.selectOptions(questions.getByLabelText('Value 1 for accuracy'), 'acc');
    await user.click(questions.getByRole('button', { name: 'Save the answer' }));
    await waitFor(() => expect(screen.queryByTestId('plan-questions')).toBeNull());
    expect(matches(backend)).toEqual([{ values: { accuracy: [{ name: 'acc', split: null, dataset: null }] }, plan_seq: 7 }]);
    expect(within(screen.getByTestId('plan-numbers')).getByRole('columnheader', { name: 'accuracy (higher is better)' })).toBeTruthy();
    expect(await text('plan-values')).toContain('accuracyaccChange');
  });

  it('keeps the column of a metric that is an open question, with the reason', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend, { accuracy: 'acc', memory: 'memory' });
    renderApp(PAGE, { backend });
    const numbers = within(await screen.findByTestId('plan-numbers'));
    expect(numbers.getByRole('columnheader', { name: 'accuracy (higher is better)' })).toBeTruthy();
    expect(numbers.getByRole('row', { name: /^CNN/ }).textContent).toMatch(/^CNN—8/);
    expect(numbers.getByTestId('plan-numbers-open').textContent!.trim()).toBe('accuracy (Plate A): no number, because it is not clear which value of the results it is.');
  });

  it('asks from which dataset a value is when a run used another one as well', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend, { accuracy: 'acc', memory: 'memory' });
    const row = { mean: null, std: null, n: 0, difference: null, looks_percent: false };
    backend.state.plans.comparison.P0006 = {
      questions: [],
      numbers: [{ metric: 'accuracy', better: 'higher', dataset: 'Plate A', rows: [{ ...row, kind: 'method', name: '' }], open: 'dataset_open', open_runs: ['R0011'], open_values: [{ name: 'acc', split: null }], by_name: false }],
      deviations: [{ kind: 'other_dataset', runs: ['R0011'], datasets: ['Plate C'], counted: true, metric: null, version: null, changed: [], reason: '' }],
    };
    const { user } = renderApp(PAGE, { backend });
    const open = within(await screen.findByTestId('plan-numbers-open'));
    expect(await text('plan-numbers-open')).toContain('accuracy (Plate A): it is not clear which dataset the value of R0011 is from, so it is left out here.');
    await user.click(open.getByRole('button', { name: 'Say which value is accuracy' }));
    const values = within(screen.getByTestId('plan-values'));
    await user.selectOptions(await values.findByLabelText('Value 1 for accuracy'), 'acc');
    await user.selectOptions(values.getByLabelText('Dataset of value 1 for accuracy'), 'Plate A');
    await user.click(values.getByRole('button', { name: 'Save the answer' }));
    await waitFor(() => expect(matches(backend)[0]).toMatchObject({ values: { accuracy: [{ name: 'acc', dataset: 'Plate A' }] } }));
    // or that the run used the planned dataset only
    expect(screen.getByLabelText('Dataset of R0011')).toBeTruthy();
    expect(screen.queryByLabelText('Dataset of R0012')).toBeNull();
  });

  it('asks for the dataset of a run also when the plan has only one', async () => {
    const backend = createMockBackend();
    lockPlan(backend, 'P0006', { ablations: [{ name: 'no gate', note: '' }] });
    addRun(backend, 'R0011', {}, { accuracy: 0.9, memory: 4 });
    const run = { run: 'R0011', kind: 'method' as const, name: '', datasets: [], source: 'label' as const, not_counted: null };
    backend.state.plans.comparison.P0006 = {
      runs: [run, { ...run, run: 'R0012', kind: 'ablation', name: 'no gate' }],
      questions: [{ kind: 'dataset_not_said', runs: ['R0011'], sources: [{ run: 'R0011', folder: '', label: '' }], metric: null, values: [], taken: false, datasets: [] }],
    };
    const { user } = renderApp(PAGE, { backend });
    const dataset = (await screen.findByLabelText('Dataset of R0011')) as HTMLSelectElement;
    expect(dataset.selectedOptions[0]!.text).toBe('Dataset: not said');
    expect(screen.queryByLabelText('Dataset of R0012')).toBeNull(); // an ablation counts on any dataset
    await user.selectOptions(dataset, 'Plate A');
    await user.click(button('Save'));
    await waitFor(() => expect(matches(backend)[0]).toMatchObject({ runs: { R0011: { kind: 'method', datasets: ['Plate A'] } } }));
  });

  it('names two sides that look like a fraction and a percentage', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    const row = { std: null, n: 2, difference: null, looks_percent: false };
    const rows = [{ ...row, kind: 'method' as const, name: '', mean: 0.9 }, { ...row, kind: 'baseline' as const, name: 'CNN', mean: 90, difference: -89.1, looks_percent: true }];
    backend.state.plans.comparison.P0006 = { numbers: [{ metric: 'accuracy', better: 'higher', dataset: 'Plate A', rows, open: null, open_runs: [], open_values: [], by_name: true }] };
    renderApp(PAGE, { backend });
    expect(await text('plan-numbers-percent')).toContain('accuracy (Plate A): our method and CNN are about a hundred times apart.');
    expect(screen.queryByTestId('plan-numbers-open')).toBeNull();
  });

  it('says that values with the planned name count beside the explained one', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    backend.state.plans.plans.P0006!.values.accuracy = { values: [{ name: 'acc', split: null, dataset: null }], at: '2026-12-02T08:00:00Z' };
    const row = { kind: 'method' as const, name: '', mean: 0.9, std: null, n: 2, difference: null, looks_percent: false };
    backend.state.plans.comparison.P0006 = { numbers: [{ metric: 'accuracy', better: 'higher', dataset: 'Plate A', rows: [row], open: null, open_runs: [], open_values: [], by_name: true }] };
    renderApp(PAGE, { backend });
    expect(await text('plan-values')).toContain('accuracyacc, and values with the same name');
  });

  it('shows the recorded evidence in one line: what was compared, whether it holds, and where it is', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    const { user } = renderApp(PAGE, { backend });
    await screen.findByTestId('plan-numbers');
    expect(screen.queryByTestId('plan-evidence')).toBeNull();
    await user.click(button('Record evidence…'));
    const dialog = within(await screen.findByRole('dialog'));
    await user.selectOptions(await dialog.findByLabelText('Metric'), 'accuracy');
    await waitFor(() => expect((dialog.getByRole('button', { name: 'Preview' }) as HTMLButtonElement).disabled).toBe(false));
    await user.click(dialog.getByRole('button', { name: 'Preview' }));
    await dialog.findByTestId('evidence-preview');
    await user.click(dialog.getByRole('button', { name: 'Record evidence' }));
    expect(await text('plan-evidence')).toBe('Recorded evidence: accuracy, compared with R0013, R0014, evidence strength 3/5. It is valid. Not verified by experiment yet: every item of the rigor checklist must pass. See it with the research point');
    expect(within(screen.getByTestId('plan-evidence')).getByRole('link').getAttribute('href')).toBe(wsPath('/points/P0006'));
  });

  it('says on the plan page why recorded evidence no longer holds', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    const arm = { seeds: [1], n: 1, mean: 0.9, std: null };
    const run = { experiment_id: 'E0001', used: true, reason: null };
    backend.state.points.find((p) => p.id === 'P0006')!.experiment_evidence = {
      metric: 'accuracy', better: 'higher', runs: [{ ...run, run_id: 'R0011', arm: 'method' }, { ...run, run_id: 'R0013', arm: 'baseline' }], values: [], method: arm, baseline: arm,
      difference: 0, paired: true, stable: false, p_value: null, seeds: 1, e_score: 1, reason: 'no_advantage', notes: [], rule_version: 'experiment-evidence-1', rigor: {}, recorded_at: '2026-12-20T10:00:00Z', void_runs: ['R0011'], card_changed: true,
    };
    renderApp(PAGE, { backend });
    const line = await text('plan-evidence');
    expect(line).toContain('No longer valid: R0011');
    expect(line).not.toContain('It is valid');
    expect(line).not.toContain('Not verified by experiment yet');
  });

  /** A record under version 1 that passes, as the server keeps it. */
  const passing = (backend: MockBackend, over: object = {}) => {
    const arm = { seeds: [1, 2, 3], n: 3, mean: 0.9, std: 0.01 };
    const run = { experiment_id: 'E0001', used: true, reason: null };
    const rigor = Object.fromEntries(['preregistered_metric', 'fair_baseline', 'no_leakage', 'sealed_evaluator', 'no_post_hoc_metric_swap'].map((i) => [i, true]));
    const compared = { baselines: ['CNN'], baselines_planned: 1, datasets: ['Plate A'], datasets_planned: 1 };
    backend.state.points.find((p) => p.id === 'P0006')!.experiment_evidence = {
      metric: 'accuracy', better: 'higher', runs: [{ ...run, run_id: 'R0011', arm: 'method' }, { ...run, run_id: 'R0013', arm: 'baseline' }], values: [], method: arm, baseline: arm,
      difference: 0.1, paired: true, stable: true, p_value: null, seeds: 3, e_score: 3, reason: 'stable', notes: [], rule_version: 'experiment-evidence-1', rigor, recorded_at: '2026-12-20T10:00:00Z', void_runs: [],
      plan: { version: 1, sha256: '1'.repeat(64), locked_at: '2026-12-01T08:00:00Z', answers: {}, compared, left_out: [], said: [], still_to_run: [], other_metrics: [] }, ...over,
    };
  };
  const SINCE = [{ run: 'R0011', why: 'set_aside', said: 'wrong learning rate', at: '2026-12-22T10:00:00Z' }];

  it('does not call recorded evidence valid after a run of it was set aside', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    passing(backend);
    renderApp(PAGE, { backend });
    expect(await text('plan-evidence')).toContain('It is valid. This is enough for "verified by experiment"');
    cleanup();
    changeView(backend, () => ({ evidence_since: SINCE }));
    renderApp(PAGE, { backend });
    const line = await text('plan-evidence');
    expect(line).toContain('Since the recording you have said something else about runs that it uses: R0011 (set aside from the plan on Dec 22, 2026: wrong learning rate).');
    expect(line).not.toContain('It is valid');
    expect(line).not.toContain('This is enough');
  });

  it('says under which version of the plan the evidence was recorded, when another one is in force', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    passing(backend);
    renderApp(PAGE, { backend });
    expect(await text('plan-evidence')).not.toContain('recorded under');
    cleanup();
    changeView(backend, (view) => ({ current: { ...view.current!, version: 2 } }));
    renderApp(PAGE, { backend });
    expect(await text('plan-evidence')).toContain('evidence strength 3/5. It was recorded under version 1 of the plan. It is valid.');
  });

  it('names void runs in a way that fits several of them', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    for (const run of backend.state.runs.filter((r) => ['R0013', 'R0014'].includes(r.id))) run.mark = 'void';
    renderApp(PAGE, { backend });
    expect(await screen.findByText(/Not counted: R0013, R0014 \(void\)\./)).toBeTruthy();
  });

  it('gives the runs of an experiment that nobody has named yet one answer at once, and sends them with one Save', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    for (const id of ['R0011', 'R0012', 'R0013']) addRun(backend, id, {}, { accuracy: 0.9, memory: 4 });
    const { user } = renderApp(PAGE, { backend });
    expect(await text('plan-questions')).toContain('What are these runs in the plan: R0011, R0012, R0013?');
    expect(isOpen('plan-runs')).toBe(true);
    await user.selectOptions(screen.getByLabelText('What R0011 is in the plan'), 'Baseline: CNN');
    await user.click(await within(screen.getByTestId('plan-run-R0011')).findByRole('button', { name: 'Same for R0012, R0013' }));
    await user.selectOptions(screen.getByLabelText('What R0013 is in the plan'), 'Not part of this plan');
    await user.type(screen.getByLabelText('Why R0013 is not part of the plan'), 'a pilot');
    expect(matches(backend)).toHaveLength(0);
    await user.click(button('Save'));
    await waitFor(() => expect(screen.queryByTestId('plan-questions')).toBeNull());
    const cnn = { kind: 'baseline', name: 'CNN', datasets: null };
    expect(matches(backend)).toEqual([{ runs: { R0011: cnn, R0012: cnn, R0013: { kind: 'none', why: 'a pilot' } }, plan_seq: 7 }]);
    expect(screen.getByText(/^Set aside from the plan: R0013 .*a pilot/)).toBeTruthy();
  });

  it('never makes the other side of the comparison the same: it is in the same experiment', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend); // R0011, R0012: our method; R0013, R0014: CNN
    for (const id of ['R0015', 'R0016']) addRun(backend, id, {}, { accuracy: 0.9, memory: 4 });
    const { user } = renderApp(PAGE, { backend });
    const row = (id: string) => within(screen.getByTestId(`plan-run-${id}`));
    await user.selectOptions(await screen.findByLabelText('What R0015 is in the plan'), 'Baseline: CNN');
    await user.click(await row('R0015').findByRole('button', { name: 'Same for R0016' }));
    expect(row('R0015').queryByRole('button', { name: /^Same for/ })).toBeNull(); // done
    // somebody corrects one run of our method: only the other one of our method was the same
    await user.selectOptions(screen.getByLabelText('What R0011 is in the plan'), 'Baseline: CNN');
    await user.selectOptions(screen.getByLabelText('What R0011 is in the plan'), 'Our method');
    expect(row('R0011').queryByRole('button', { name: /^Same for/ })).toBeNull(); // R0012 is that already
    await user.selectOptions(screen.getByLabelText('What R0011 is in the plan'), 'Not part of this plan');
    expect(row('R0011').getByRole('button', { name: 'Same for R0012' })).toBeTruthy();
    await user.click(button('Save'));
    await waitFor(() => expect(matches(backend)).toHaveLength(1));
    const cnn = { kind: 'baseline', name: 'CNN', datasets: null };
    expect(matches(backend)[0]).toMatchObject({ runs: { R0015: cnn, R0016: cnn, R0011: { kind: 'none', why: '' } } });
    expect(Object.keys((matches(backend)[0] as { runs: object }).runs)).toHaveLength(3);
  });

  it('asks which dataset a run used: not said, as the run says, or another than planned', async () => {
    const backend = createMockBackend();
    lockPlan(backend, 'P0006', { datasets: [{ name: 'Plate A', note: '' }, { name: 'Plate B', note: '' }] });
    addRun(backend, 'R0011', { role: 'method', dataset: 'Plate A' }, { accuracy: 0.9, memory: 4 });
    addRun(backend, 'R0012', { role: 'method', dataset: 'Plate C' }, { accuracy: 0.9, memory: 4 });
    for (const id of ['R0013', 'R0014']) addRun(backend, id, { role: 'method' }, { accuracy: 0.9, memory: 4 });
    const { user } = renderApp(PAGE, { backend });
    expect(await text('plan-questions')).toContain('Which dataset did these runs use: R0013, R0014?');
    const dataset = (id: string) => screen.getByLabelText(`Dataset of ${id}`) as HTMLSelectElement;
    const now = (id: string) => dataset(id).selectedOptions[0]!.text;
    expect(now('R0011')).toBe('As the run says: Plate A');
    expect(now('R0012')).toBe('Dataset: as the run says');
    expect(screen.getByTestId('plan-run-R0012').textContent).toContain('Not counted (');
    for (const id of ['R0013', 'R0014']) expect(now(id)).toBe('Dataset: not said');
    // the question leads to the first run that is open
    await user.click(screen.getByRole('button', { name: 'Say what they are' }));
    expect(document.activeElement).toBe(dataset('R0013'));
    await user.selectOptions(dataset('R0013'), 'Plate B');
    await user.click(await within(screen.getByTestId('plan-run-R0013')).findByRole('button', { name: 'Same for R0014' })); // not R0011, which has one
    await user.click(button('Save'));
    const ours = { kind: 'method', name: '', datasets: ['Plate B'] };
    await waitFor(() => expect(matches(backend)).toEqual([{ runs: { R0013: ours, R0014: ours }, plan_seq: 7 }]));
    await waitFor(() => expect(now('R0013')).toBe('Plate B'));
  });

  it('leads to the run that is not said yet', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    addRun(backend, 'R0015', {}, { accuracy: 0.9 });
    const { user } = renderApp(PAGE, { backend });
    await user.click(await screen.findByRole('button', { name: 'Say what they are' }));
    expect(document.activeElement).toBe(screen.getByLabelText('What R0015 is in the plan'));
  });

  it('takes the answer about a run back, but not what the run itself says', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    backend.state.plans.plans.P0006!.runs.R0011 = { kind: 'none', name: '', datasets: null, why: 'a pilot', at: '2026-12-04T08:00:00Z' };
    const { user } = renderApp(PAGE, { backend });
    const item = (id: string) => screen.getByLabelText(`What ${id} is in the plan`) as HTMLSelectElement;
    await screen.findByTestId('plan-runs');
    await user.selectOptions(item('R0012'), 'Baseline: CNN');
    await user.selectOptions(item('R0012'), 'Not said');
    expect(item('R0012').selectedOptions[0]!.text).toBe('Our method'); // its label
    await user.selectOptions(item('R0011'), 'Not said');
    await user.click(button('Save'));
    await waitFor(() => expect(matches(backend)).toEqual([{ runs: { R0011: null }, plan_seq: 7 }]));
    await waitFor(() => expect(item('R0011').selectedOptions[0]!.text).toBe('Our method'));
  });

  it('writes no answer about a run over one that was given in another window', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    addRun(backend, 'R0015', {}, { accuracy: 0.9 });
    const { user } = renderApp(PAGE, { backend });
    const item = () => screen.getByLabelText('What R0015 is in the plan') as HTMLSelectElement;
    await screen.findByTestId('plan-questions');
    await user.selectOptions(item(), 'Our method');
    const theirs = { kind: 'none' as const, name: '', datasets: null, why: 'wrong learning rate', at: '2026-12-04T08:00:00Z' };
    await act(async () => {
      const plan = backend.state.plans.plans.P0006!;
      plan.runs.R0015 = theirs;
      plan.planSeq = 8;
      backend.emit('plan.matched', 'P0006', {} as never, { kind: 'user', id: 'user' } as OrangeEvent['actor']);
    });
    await waitFor(() => expect(screen.queryByTestId('plan-questions')).toBeNull()); // the page has heard of it
    expect(isOpen('plan-runs')).toBe(true); // and the choice is still in sight
    await user.click(button('Save'));
    expect((await screen.findByRole('alert')).textContent).toContain('so this was not saved. The page now shows what is there; please answer again.');
    expect(backend.state.plans.plans.P0006!.runs.R0015).toEqual(theirs);
    expect(item().selectedOptions[0]!.text).toBe('Not part of this plan');
    expect((screen.getByLabelText('Why R0015 is not part of the plan') as HTMLInputElement).value).toBe('wrong learning rate');
    // whoever answers now has seen it
    await user.selectOptions(item(), 'Our method');
    await user.click(button('Save'));
    await waitFor(() => expect(backend.state.plans.plans.P0006!.runs.R0015).toMatchObject({ kind: 'method' }));
  });

  it('does not fall back to what it asked for before an answer was saved', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addRun(backend, 'R0011', {}, { accuracy: 0.9, memory: 4 });
    const release = holdAnswer(backend, 'GET', PLAN_PATH, 2);
    const { user, queryClient } = renderApp(PAGE, { backend });
    await user.selectOptions(await screen.findByLabelText('What R0011 is in the plan'), 'Our method');
    await waitFor(() => expect(backend.sources.size).toBe(1));
    backend.sources.clear(); // an event would have it read again
    act(() => void queryClient.invalidateQueries());
    await waitFor(() => expect(requestsTo(backend, 'GET', PLAN_PATH)).toHaveLength(2));
    await user.click(button('Save'));
    await waitFor(() => expect(screen.queryByTestId('plan-questions')).toBeNull());
    await act(async () => release());
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect(screen.queryByTestId('plan-questions')).toBeNull();
  });

  it('two answers of one page are no conflict, in whatever order they were begun and sent', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend, { accuracy: 'acc', memory: 'mem' });
    const release = holdAnswer(backend, 'POST', /\/plan\/match$/);
    const { user } = renderApp(PAGE, { backend });
    await screen.findByTestId('plan-questions');
    await waitFor(() => expect(backend.sources.size).toBe(1));
    backend.sources.clear(); // no event tells the page what it changed itself
    await user.selectOptions(screen.getByLabelText('What R0011 is in the plan'), 'Not part of this plan');
    const none = screen.getAllByRole('button', { name: 'It was not measured' });
    await user.click(none[0]!);
    await user.click(none[1]!); // the first is still under way
    await act(async () => void (await new Promise((resolve) => setTimeout(resolve, 20))));
    expect(matches(backend)).toHaveLength(1); // one after the other
    await act(async () => release());
    await waitFor(() => expect(matches(backend)).toHaveLength(2));
    await waitFor(() => expect(screen.queryByTestId('plan-questions')).toBeNull());
    await user.click(button('Save'));
    await waitFor(() => expect(backend.state.plans.plans.P0006!.runs.R0011).toMatchObject({ kind: 'none' }));
    expect(backend.state.plans.plans.P0006!.values).toMatchObject({ accuracy: { values: 'not_measured' }, memory: { values: 'not_measured' } });
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('asks again when the plan changed before an answer was saved', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend, { accuracy: 'acc', memory: 'memory' });
    const { user } = renderApp(PAGE, { backend });
    const questions = within(await screen.findByTestId('plan-questions'));
    backend.failNext('POST', /\/plan\/match$/, 409, 'conflict', 'the plan changed', {});
    await user.click(questions.getByRole('button', { name: 'It was not measured' }));
    expect((await questions.findByRole('alert')).textContent).toContain('please answer again');
  });

  const two = { metrics: [PLAN.metrics[0]!], datasets: [{ name: 'Plate A', note: '' }, { name: 'Plate B', note: '' }] };
  const asked = (kind: 'name_open' | 'split_open', datasets: string[], values: { name: string; split: string | null }[]) => ({ questions: [{ kind, runs: ['R0011'], sources: [], metric: 'accuracy', values, taken: false, datasets }] });

  it('asks for the value on one dataset and keeps what was said about the other', async () => {
    const backend = createMockBackend();
    lockPlan(backend, 'P0006', two);
    addResults(backend);
    const before = { name: 'acc', split: null, dataset: 'Plate A' };
    backend.state.plans.plans.P0006!.values.accuracy = { values: [before], at: '2026-12-04T08:00:00Z' };
    backend.state.plans.comparison.P0006 = asked('name_open', ['Plate B'], [{ name: 'top1', split: null }]);
    const { user } = renderApp(PAGE, { backend });
    const box = within(await screen.findByTestId('plan-questions'));
    expect((box.getByLabelText('Value 1 for accuracy') as HTMLSelectElement).selectedOptions[0]!.text).toBe('acc');
    expect((box.getByLabelText('Dataset of value 1 for accuracy') as HTMLSelectElement).value).toBe('Plate A');
    expect((box.getByLabelText('Dataset of value 2 for accuracy') as HTMLSelectElement).value).toBe('Plate B');
    await user.selectOptions(box.getByLabelText('Value 2 for accuracy'), 'top1');
    await user.click(box.getByRole('button', { name: 'Save the answer' }));
    await waitFor(() => expect(matches(backend)).toEqual([{ values: { accuracy: [before, { name: 'top1', split: null, dataset: 'Plate B' }] }, plan_seq: 7 }]));
  });

  it('asks which data split is the planned one, and sends it', async () => {
    const backend = createMockBackend();
    lockPlan(backend, 'P0006', two);
    addResults(backend);
    backend.state.plans.plans.P0006!.values.accuracy = { values: [{ name: 'acc', split: null, dataset: null }], at: '2026-12-04T08:00:00Z' };
    backend.state.plans.comparison.P0006 = asked('split_open', ['Plate A', 'Plate B'], [{ name: 'acc', split: 'val' }, { name: 'acc', split: 'test' }, { name: 'acc', split: null }]);
    const { user } = renderApp(PAGE, { backend });
    const box = within(await screen.findByTestId('plan-questions'));
    const value = box.getByLabelText('Value 1 for accuracy') as HTMLSelectElement;
    expect([...value.options].map((o) => o.text)).toEqual(['Choose a value', 'acc (val)', 'acc (test)', 'acc (no data split named)']);
    expect(value.value).toBe(''); // "acc" alone is what the question is about
    await user.selectOptions(value, 'acc (test)');
    await user.click(box.getByRole('button', { name: 'Save the answer' }));
    await waitFor(() => expect(matches(backend)).toEqual([{ values: { accuracy: [{ name: 'acc', split: 'test', dataset: null }] }, plan_seq: 7 }]));
  });

  it('says what a reader of the plan and its results has to know', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    backend.state.plans.plans.P0006!.verdict = { version: 1, verdict: 'reached', note: '', at: '2026-12-04T08:00:00Z' };
    changeView(backend, (view) => ({
      claim_differs: true,
      current: { ...view.current!, file: 'changed' },
      versions: [...view.versions, { ...view.versions[0]!, version: 2, clock_back: true }],
      comparison: { ...view.comparison!, items: view.comparison!.items.map((i, n) => ({ ...i, without_seed: n === 1 ? 2 : 0 })) },
    }));
    const { user } = renderApp(PAGE, { backend });
    for (const note of [/^The card has another hypothesis or method/, /contract\.yaml was changed by hand/, /^The dates of the versions do not rise/, /^CNN \(Plate A\): 2 runs have no single known seed\./]) expect(await screen.findByText(note)).toBeTruthy();
    // a verdict on version 1 has to be given again for version 2
    const verdict = within(screen.getByTestId('plan-verdict'));
    expect(verdict.getByText('You gave it for an earlier version: Reached (version 1).')).toBeTruthy();
    await user.click(verdict.getByRole('button', { name: 'Save the verdict' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/plan\/verdict$/)).toHaveLength(1));
  });

  it('says nothing of that where there is nothing to say', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    renderApp(PAGE, { backend });
    await screen.findByTestId('plan-numbers');
    for (const note of [/^The card has another hypothesis/, /changed by hand/, /^The dates of the versions/, /no single known seed/, /^You gave it for an earlier version/]) expect(screen.queryByText(note)).toBeNull();
  });

  it('lets a wide table scroll in its box: no grid around it grows with it', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    renderApp(PAGE, { backend });
    for (const id of ['plan-numbers', 'plan-runs']) {
      let el = (await screen.findByTestId(id)).querySelector('table')!.parentElement!;
      expect(el.className).toContain('overflow-x-auto');
      for (; el.id !== 'main'; el = el.parentElement!) if (el.classList.contains('grid')) expect(el.className).toMatch(/grid-cols-1/);
    }
  });

  it('shows a start without a time zone as it stands in run.json', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addRun(backend, 'R0011', { role: 'method', dataset: 'Plate A' }, { accuracy: 0.9, memory: 4 }, { started_at: '2026-12-03T23:30:00Z', start_check: 'no_zone' });
    const before = process.env.TZ;
    process.env.TZ = 'Asia/Shanghai';
    try {
      renderApp(PAGE, { backend });
      const times = await text('plan-times');
      expect(times).toContain('Version 1 was locked Dec 1, 2026, 04:00 PM.'); // the clock of this computer
      expect(times).toContain('Dec 3, 2026, 11:30 PM');
      expect(times).toContain('run.json names no time zone');
    } finally {
      process.env.TZ = before;
    }
  });

  it('still shows the plan when the results cannot be read', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    backend.state.plans.comparison.P0006 = null;
    renderApp(PAGE, { backend });
    expect(await text('plan-sheet')).toContain(PLAN.hypothesis);
    expect(screen.getByText(/^Orange cannot read the results/)).toBeTruthy();
    expect(screen.queryByTestId('plan-progress')).toBeNull();
  });

  it('shows the plan of an archived point without anything that would be refused', async () => {
    const backend = createMockBackend();
    lockPlan(backend, 'P0006', {}, { draft: { ...PLAN, seeds: 9 } });
    addRun(backend, 'R0011', {}, { acc: 0.9 });
    backend.state.points.find((p) => p.id === 'P0006')!.status = 'archived';
    renderApp(`${PAGE}?edit=1`, { backend });
    expect(await text('plan-progress')).toContain('0 of 4 results in');
    expect(screen.getByText(/^The research point is archived\./)).toBeTruthy();
    for (const name of ['Import a result…', 'Record evidence…', 'Change the plan', 'Go on changing the plan', 'Save', 'Save the verdict', 'Lock the plan…']) expect(screen.queryByRole('button', { name })).toBeNull();
    expect(screen.queryByTestId('plan-form')).toBeNull();
    expect(screen.queryByTestId('plan-questions')).toBeNull();
    expect(button('Print or save as PDF')).toBeTruthy();
  });

  it('says that a changed plan counts only once it is locked', async () => {
    const backend = createMockBackend();
    lockPlan(backend, 'P0006', {}, { draft: { ...PLAN, seeds: 9 } });
    const { user } = renderApp(PAGE, { backend });
    expect(await screen.findByText(/Until you lock it, version 1 stays in force\./)).toBeTruthy();
    expect(screen.queryByText('Version 1 stays in force until you lock the new one.')).toBeNull();
    await user.click(button('Go on changing the plan'));
    expect(screen.getByRole('heading', { name: 'Change the plan' })).toBeTruthy();
    expect(screen.getByText('Version 1 stays in force until you lock the new one.')).toBeTruthy();
    expect((await field('Random seeds per method and dataset')).value).toBe('9');
    await user.click(button('Back to the plan in force'));
    expect(await text('plan-progress')).toBe('No results yet.');
  });

  it('prints the sheet and nothing else, also while it is folded', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend);
    const { user } = renderApp(PAGE, { backend });
    const sheet = await screen.findByTestId('plan-sheet');
    expect(button('The whole plan').getAttribute('aria-expanded')).toBe('false');
    const onPaper = (el: Element | null): boolean => !el || (!el.classList.contains('print:hidden') && onPaper(el.parentElement));
    expect(onPaper(sheet)).toBe(true);
    for (const el of [...screen.getAllByRole('banner'), screen.getByRole('heading', { level: 1, name: 'Experiment plan' }), screen.getByTestId('plan-progress'), screen.getByTestId('plan-versions'), button('The whole plan')]) expect(onPaper(el)).toBe(false);
    expect(sheet.closest('.hidden')!.classList.contains('print:block')).toBe(true);
    const print = vi.spyOn(window, 'print').mockImplementation(() => {});
    await user.click(button('Print or save as PDF'));
    expect(print).toHaveBeenCalledOnce();
    expect(screen.getByRole('link', { name: 'Save as Markdown' }).getAttribute('href')).toBe(`/api/workspaces/${PAGE.split('/')[2]}/points/P0006/plan/export?version=1&locale=en`);
  });

  it('works in Chinese', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    addResults(backend, { accuracy: 'acc', memory: 'memory' });
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    renderApp(PAGE, { backend, locale: 'zh-CN' });
    expect(await text('plan-progress')).toBe('计划中的结果都有了。');
    expect(await text('plan-questions')).toContain('结果里哪个值是计划的指标 accuracy（Plate A）？');
    expect(button('导入结果…')).toBeTruthy();
    expect(screen.getAllByText('与它同名的值')).toHaveLength(2);
  });
});
