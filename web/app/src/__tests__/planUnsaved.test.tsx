/** The form of the experiment plan keeps what somebody types, whatever happens to the plan or the login meanwhile. */
import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { OrangeEvent, PlanContent } from '@orange/sdk';
import { createMockBackend, type MockBackend } from '../mocks/backend';
import { holdAnswer, lockPlan, PLAN } from '../test/plans';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

const PAGE = wsPath('/points/P0006/plan');
const PLAN_PATH = /\/points\/P0006\/plan$/;
const puts = (backend: MockBackend) => requestsTo(backend, 'PUT', PLAN_PATH).map((r) => r.body as { plan: PlanContent | null; draft_seq: number });
const stop = () => screen.findByLabelText('When to stop') as Promise<HTMLTextAreaElement>;
const button = (name: string) => screen.getByRole('button', { name }) as HTMLButtonElement;
const status = async () => (await screen.findByTestId('plan-saved')).textContent;
const kept = (backend: MockBackend) => backend.state.plans.plans.P0006!;
const pointOf = (backend: MockBackend) => backend.state.points.find((p) => p.id === 'P0006')!;

function draft(backend: MockBackend) {
  backend.state.plans.plans.P0006 = { draft: { ...PLAN }, draftAt: '2026-12-02T08:00:00Z', draftSeq: 3, planSeq: 0, versions: [], runs: {}, values: {}, verdict: null };
}
/** Somebody else changes something, and this page hears of it. */
const elsewhere = (backend: MockBackend, type: 'plan.saved' | 'plan.locked' | 'point.archived', change: () => void) =>
  act(async () => {
    change();
    backend.emit(type, 'P0006', {} as never, { kind: 'user', id: 'user' } as OrangeEvent['actor']);
  });
const lockedElsewhere = (backend: MockBackend) =>
  elsewhere(backend, 'plan.locked', () => {
    lockPlan(backend, 'P0006', { stop: 'Theirs.' });
    Object.assign(kept(backend), { draftSeq: 9, planSeq: 9 });
  });

afterEach(() => void vi.useRealTimers());

describe('experiment plan: text that is not saved yet', () => {
  it('stays when version 1 is locked elsewhere, and can be saved for version 2', async () => {
    const backend = createMockBackend();
    draft(backend);
    const { user } = renderApp(PAGE, { backend });
    await user.type(await stop(), ' Mine.');
    await lockedElsewhere(backend);
    const box = within(await screen.findByTestId('plan-conflict')); // at once, not with the next save
    expect(box.getByText(/Your text is still here, and nothing was overwritten\./)).toBeTruthy();
    expect((await stop()).value).toBe('After two weeks. Mine.');
    expect(puts(backend)).toHaveLength(0);

    await user.click(box.getByRole('button', { name: 'Save my text instead' }));
    await waitFor(() => expect(kept(backend).draft?.stop).toBe('After two weeks. Mine.'));
    // somebody who was writing goes on writing
    await waitFor(() => expect(screen.queryByTestId('plan-conflict')).toBeNull());
    expect((await stop()).value).toBe('After two weeks. Mine.');
    await user.type(await stop(), ' More.');
    await user.click(button('Back to the plan in force'));
    expect(await screen.findByText(/Until you lock it, version 1 stays in force\./)).toBeTruthy();
    expect(screen.queryByTestId('plan-form')).toBeNull();
    expect(kept(backend).draft?.stop).toBe('After two weeks. Mine. More.');
  });

  it('gives way to the saved version when the user says so', async () => {
    const backend = createMockBackend();
    draft(backend);
    const { user } = renderApp(PAGE, { backend });
    await user.type(await stop(), ' Mine.');
    await lockedElsewhere(backend);
    await user.click(within(await screen.findByTestId('plan-conflict')).getByRole('button', { name: 'Load the saved version' }));
    await waitFor(async () => expect((await stop()).value).toBe('Theirs.'));
    await user.click(button('Back to the plan in force'));
    expect(await screen.findByText(/^Version 1, locked/)).toBeTruthy();
    expect(puts(backend)).toHaveLength(0);
  });

  it('a form without such text makes room for the plan that was locked, and shows what was saved elsewhere', async () => {
    const backend = createMockBackend();
    draft(backend);
    renderApp(PAGE, { backend });
    expect((await stop()).value).toBe('After two weeks.');
    await elsewhere(backend, 'plan.saved', () => {
      kept(backend).draft = { ...PLAN, stop: 'Theirs.' };
      kept(backend).draftSeq = 5;
    });
    await waitFor(async () => expect((await stop()).value).toBe('Theirs.'));
    expect(screen.queryByTestId('plan-conflict')).toBeNull();
    await lockedElsewhere(backend);
    expect(await screen.findByText(/^Version 1, locked/)).toBeTruthy();
    expect(screen.queryByTestId('plan-form')).toBeNull();
  });

  it('stays when the research point is archived elsewhere, and can be saved once it is restored', async () => {
    const backend = createMockBackend();
    draft(backend);
    const { user, router } = renderApp(PAGE, { backend });
    await user.type(await stop(), ' Mine.');
    const before = pointOf(backend).status;
    await elsewhere(backend, 'point.archived', () => void (pointOf(backend).status = 'archived'));
    expect(await screen.findByText(/^The last changes here are not saved, and right now they cannot be\./)).toBeTruthy();
    expect((await stop()).value).toBe('After two weeks. Mine.');
    expect(button('Lock the plan…').disabled).toBe(true);
    expect(button('Discard the draft').disabled).toBe(true);

    await user.click(screen.getByRole('link', { name: /^← P0006/ }));
    const dialog = within(await screen.findByRole('dialog', { name: 'Your last changes are not saved' }));
    expect(dialog.getByText(/The research point is archived\./)).toBeTruthy();
    await user.click(dialog.getByRole('button', { name: 'Stay here' }));
    expect(router.state.location.pathname).toBe(PAGE);

    await elsewhere(backend, 'point.archived', () => void (pointOf(backend).status = before));
    await waitFor(() => expect(button('Lock the plan…').disabled).toBe(false));
    expect(screen.queryByText(/^The last changes here are not saved/)).toBeNull();
    await user.click(button('Save now'));
    await waitFor(() => expect(kept(backend).draft?.stop).toBe('After two weeks. Mine.'));
  });

  it('can be left behind in an archived research point, after the question', async () => {
    const backend = createMockBackend();
    lockPlan(backend);
    const { user } = renderApp(`${PAGE}?edit=1`, { backend });
    await user.type(await stop(), ' Mine.');
    await elsewhere(backend, 'point.archived', () => void (pointOf(backend).status = 'archived'));
    await screen.findByText(/^The last changes here are not saved/);
    await user.click(button('Back to the plan in force'));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Leave without saving' }));
    expect(await screen.findByText(/^Version 1, locked/)).toBeTruthy();
    expect(screen.queryByTestId('plan-form')).toBeNull();
  });

  it('is still there after the login ended, and after the next one', async () => {
    const backend = createMockBackend();
    draft(backend);
    const { user } = renderApp(PAGE, { backend });
    await waitFor(() => expect(backend.sources.size).toBe(1));
    const [old] = [...backend.sources];
    await user.type(await stop(), ' Mine.');
    backend.failNext('PUT', PLAN_PATH, 401, 'auth.required', 'No session');
    await user.click(button('Save now'));
    expect(await screen.findByRole('heading', { name: 'Not signed in' })).toBeTruthy();
    expect(screen.getByText(/^If you were writing something on this page, it is still there/)).toBeTruthy();
    expect(screen.queryByRole('button', { name: 'Save now' })).toBeNull(); // nothing of the page can be reached
    expect(screen.getByTestId('plan-form').closest('[hidden]')).not.toBeNull();

    const goOn = screen.getByRole('button', { name: 'I signed in again — go on' });
    expect(document.activeElement).toBe(goOn);
    backend.failNext('GET', /^\/workspaces$/, 401, 'auth.required', 'No session');
    await user.click(goOn);
    expect((await screen.findByRole('alert')).textContent).toBe('This browser is not signed in yet. Run the command above first.');
    await user.click(goOn);
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'Not signed in' })).toBeNull());
    expect((await stop()).value).toBe('After two weeks. Mine.');
    await waitFor(() => expect(kept(backend).draft?.stop).toBe('After two weeks. Mine.')); // at once
    await waitFor(async () => expect(await status()).toMatch(/^Saved /));
    // and live updates are back
    expect([...backend.sources].filter((s) => s !== old)).toHaveLength(1);
  });

  it('is still there in a dialog, which no key closes meanwhile', async () => {
    const backend = createMockBackend();
    lockPlan(backend, 'P0006', {}, { draft: { ...PLAN, seeds: 9 } });
    const { user } = renderApp(`${PAGE}?edit=1`, { backend });
    await user.click(await screen.findByRole('button', { name: 'Lock the plan…' }));
    await user.type(await screen.findByLabelText('Why does the plan change?'), 'Two seeds scatter.');
    backend.failNext('POST', /\/plan\/lock$/, 401, 'auth.required', 'No session');
    await waitFor(() => expect(button('Lock version 2').disabled).toBe(false));
    await user.click(button('Lock version 2'));
    const goOn = await screen.findByRole('button', { name: 'I signed in again — go on' });
    expect(screen.queryByRole('dialog')).toBeNull();
    await user.keyboard('{Escape}');
    await user.click(goOn);
    expect(((await screen.findByLabelText('Why does the plan change?')) as HTMLTextAreaElement).value).toBe('Two seeds scatter.');
    await waitFor(() => expect(button('Lock version 2').disabled).toBe(false));
    await user.click(button('Lock version 2'));
    expect(await screen.findByText(/^Version 2, locked/)).toBeTruthy();
  });

  it('goes out by itself once the server can be reached again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const backend = createMockBackend();
    draft(backend);
    renderApp(PAGE, { backend });
    fireEvent.change(await stop(), { target: { value: 'Mine.' } });
    fireEvent.blur(await stop());
    backend.failNext('PUT', PLAN_PATH, 503, 'internal', 'away');
    await act(() => vi.advanceTimersByTimeAsync(3_500));
    expect(await status()).toMatch(/^Not saved\. /);
    await act(() => vi.advanceTimersByTimeAsync(61_000));
    expect(kept(backend).draft?.stop).toBe('Mine.');
    expect(await status()).toMatch(/^Saved /);
  });

  it('waits longer each time while the server cannot be reached', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const backend = createMockBackend();
    draft(backend);
    const { fetch } = backend;
    const at: number[] = [];
    backend.fetch = async (input, init) => {
      if (init?.method !== 'PUT') return fetch(input, init);
      at.push(Date.now());
      throw new TypeError('Failed to fetch');
    };
    renderApp(PAGE, { backend });
    fireEvent.change(await stop(), { target: { value: 'Mine.' } });
    fireEvent.blur(await stop());
    for (let n = 0; n < 65; n += 1) await act(() => vi.advanceTimersByTimeAsync(15_000));
    expect(at.slice(1).map((t, n) => Math.round((t - at[n]!) / 60_000))).toEqual([1, 2, 4, 8]);
    expect((await stop()).value).toBe('Mine.');
  });

  it('is saved before the sign-out; when that fails, the page asks and nobody is signed out', async () => {
    const backend = createMockBackend();
    draft(backend);
    const { user } = renderApp(PAGE, { backend });
    const signedOut = () => requestsTo(backend, 'DELETE', /^\/auth\/session$/).length;
    await user.type(await stop(), ' Mine.');
    backend.failNext('PUT', PLAN_PATH, 500, 'internal', 'boom');
    await user.click(screen.getByTestId('sign-out'));
    await user.click(within(await screen.findByRole('dialog', { name: 'Your last changes are not saved' })).getByRole('button', { name: 'Stay here' }));
    expect(signedOut()).toBe(0);
    expect((await stop()).value).toBe('After two weeks. Mine.');
    await user.click(screen.getByTestId('sign-out'));
    expect(await screen.findByRole('heading', { name: 'Not signed in' })).toBeTruthy();
    expect(kept(backend).draft?.stop).toBe('After two weeks. Mine.');
    expect(signedOut()).toBe(1);
    // the user left: nothing stays behind the page
    expect(screen.queryByText(/^If you were writing something/)).toBeNull();
    expect(document.querySelector('[hidden]')).toBeNull();
  });

  it('is no conflict with a save of this page whose answer got lost', async () => {
    const backend = createMockBackend();
    draft(backend);
    const { fetch } = backend;
    let lose = true;
    backend.fetch = async (input, init) => {
      const response = await fetch(input, init);
      if (init?.method === 'PUT' && lose) {
        lose = false;
        throw new TypeError('Failed to fetch');
      }
      return response;
    };
    const { user } = renderApp(PAGE, { backend });
    await user.type(await stop(), ' One.');
    await waitFor(() => expect(backend.sources.size).toBe(1));
    backend.sources.clear(); // the live updates are gone with the connection
    await user.click(button('Save now'));
    await waitFor(async () => expect(await status()).toMatch(/^Not saved\. /));
    expect(kept(backend).draft?.stop).toBe('After two weeks. One.'); // the server has it
    await user.type(await stop(), ' Two.');
    await user.click(button('Save now'));
    await waitFor(() => expect(kept(backend).draft?.stop).toBe('After two weeks. One. Two.'));
    await waitFor(async () => expect(await status()).toMatch(/^Saved /));
    expect(screen.queryByTestId('plan-conflict')).toBeNull();
  });

  it('is not sent and not locked while a conflict is open', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const backend = createMockBackend();
    draft(backend);
    renderApp(PAGE, { backend });
    fireEvent.change(await stop(), { target: { value: 'Mine.' } });
    await elsewhere(backend, 'plan.saved', () => {
      kept(backend).draft = { ...PLAN, stop: 'Theirs.' };
      kept(backend).draftSeq = 5;
    });
    await screen.findByTestId('plan-conflict');
    expect(button('Lock the plan…').disabled).toBe(true);
    fireEvent.change(await stop(), { target: { value: 'Mine, longer.' } });
    fireEvent.blur(await stop());
    await act(() => vi.advanceTimersByTimeAsync(65_000));
    expect(puts(backend)).toHaveLength(0);
    expect(kept(backend).draft?.stop).toBe('Theirs.');
  });

  it('is sent when the window is hidden, and the browser asks before the window closes', async () => {
    const backend = createMockBackend();
    draft(backend);
    renderApp(PAGE, { backend });
    fireEvent.change(await stop(), { target: { value: 'Mine.' } });
    const state = vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
    fireEvent(document, new Event('visibilitychange'));
    await waitFor(() => expect(kept(backend).draft?.stop).toBe('Mine.'));
    state.mockRestore();
    await waitFor(async () => expect(await status()).toMatch(/^Saved /));
    const close = () => fireEvent(window, new Event('beforeunload', { cancelable: true })); // false: the browser asks
    expect(close()).toBe(true);
    fireEvent.change(await stop(), { target: { value: 'Mine again.' } });
    expect(close()).toBe(false);
    await waitFor(() => expect(kept(backend).draft?.stop).toBe('Mine again.'));
  });

  it('does not fall back to a view that was asked for before the save', async () => {
    const backend = createMockBackend();
    draft(backend);
    const release = holdAnswer(backend, 'GET', PLAN_PATH, 2);
    const { user, queryClient } = renderApp(PAGE, { backend });
    await user.type(await stop(), ' Mine.');
    act(() => void queryClient.invalidateQueries());
    await waitFor(() => expect(requestsTo(backend, 'GET', PLAN_PATH)).toHaveLength(2));
    await user.click(button('Save now'));
    await waitFor(async () => expect(await status()).toMatch(/^Saved /));
    await act(async () => release());
    await act(() => new Promise((resolve) => setTimeout(resolve, 20)));
    expect((await stop()).value).toBe('After two weeks. Mine.');
    expect(screen.queryByTestId('plan-conflict')).toBeNull();
  });
});
