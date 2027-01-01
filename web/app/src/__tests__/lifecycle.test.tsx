import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { allowedActions, isBackwardStage, needsRescore } from '../lib/points';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

const flags = { needs_input: false, paused: false, failed: false, stale: false };

describe('work-stage actions (plan §5.2)', () => {
  it('offers start → change stage / complete → purge for the right statuses', () => {
    expect(allowedActions({ status: 'selected', pinned: false, flags })).toContain('start_work');
    const working = allowedActions({ status: 'in_progress', pinned: false, flags });
    expect(working).toEqual(expect.arrayContaining(['advance_stage', 'complete', 'pause']));
    expect(working).not.toContain('purge');
    expect(allowedActions({ status: 'archived', pinned: false, flags })).toEqual(['restore', 'purge']);
    expect(isBackwardStage('writing', 'experimenting')).toBe(true);
    expect(isBackwardStage('planning', 'writing')).toBe(false);
    expect(isBackwardStage(null, 'planning')).toBe(false);
    expect(needsRescore({ status: 'inconclusive', legacy_scores: true })).toBe(true);
    expect(needsRescore({ status: 'archived', legacy_scores: true })).toBe(false);
  });

  it('starts work on a selected point and moves it through the stages', async () => {
    const { user, backend } = renderApp(wsPath('/points/P0006'));
    await screen.findByRole('heading', { level: 1 });
    await user.click(screen.getByRole('button', { name: /Start working on P0006/ }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points\/P0006\/start_work$/)).toHaveLength(1));

    await user.click(await screen.findByRole('button', { name: /Change the work stage of P0006/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Change the stage of P0006' });
    // the next stage is proposed; moving forward needs no reason
    expect((within(dialog).getByRole('radio', { name: 'Experimenting' }) as HTMLInputElement).checked).toBe(true);
    await user.click(within(dialog).getByRole('button', { name: 'Change stage' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points\/P0006\/advance_stage$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/points\/P0006\/advance_stage$/)[0]!.body).toMatchObject({ stage: 'experimenting' });

    // going back needs a reason
    await user.click(await screen.findByRole('button', { name: /Change the work stage of P0006/ }));
    const back = await screen.findByRole('dialog', { name: 'Change the stage of P0006' });
    await user.click(within(back).getByRole('radio', { name: 'Planning' }));
    const submit = within(back).getByRole('button', { name: 'Change stage' }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    await user.type(within(back).getByLabelText(/Why go back/), 'the baseline changed');
    expect(submit.disabled).toBe(false);
    await user.click(submit);
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points\/P0006\/advance_stage$/)).toHaveLength(2));
    expect(requestsTo(backend, 'POST', /\/points\/P0006\/advance_stage$/)[1]!.body).toMatchObject({
      stage: 'planning',
      reason: 'the baseline changed',
    });
  });

  it('asks before marking a point completed (it never returns to a work stage)', async () => {
    const { user, backend } = renderApp(wsPath('/points/P0006'));
    await screen.findByRole('heading', { level: 1 });
    await user.click(screen.getByRole('button', { name: /Start working on P0006/ }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points\/P0006\/start_work$/)).toHaveLength(1));

    await user.click(await screen.findByRole('button', { name: /Mark P0006 completed/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Mark P0006 as completed' });
    expect(within(dialog).getByText(/cannot go back/)).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(requestsTo(backend, 'POST', /\/points\/P0006\/complete$/)).toHaveLength(0);

    await user.click(screen.getByRole('button', { name: /Mark P0006 completed/ }));
    const again = await screen.findByRole('dialog', { name: 'Mark P0006 as completed' });
    expect(requestsTo(backend, 'POST', /\/points\/P0006\/complete$/)).toHaveLength(0);
    await user.click(within(again).getByRole('button', { name: 'Mark completed' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points\/P0006\/complete$/)).toHaveLength(1));
  });

  it('deletes an archived point only after the id is typed, then leaves the page', async () => {
    const { user, backend, router } = renderApp(wsPath('/points/P0008'));
    await screen.findByRole('heading', { level: 1 });
    await user.click(screen.getByRole('button', { name: /Delete P0008 permanently/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Delete P0008 permanently' });
    const submit = within(dialog).getByRole('button', { name: 'Delete permanently' }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    await user.type(within(dialog).getByLabelText('Type P0008 to confirm'), 'p0008');
    expect(submit.disabled).toBe(false);
    await user.click(submit);
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points\/P0008\/purge$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/points\/P0008\/purge$/)[0]!.body).toMatchObject({ confirm: true });
    await waitFor(() => expect(router.state.location.pathname).toMatch(/\/points$/));
  });
});

describe('score review (plan §5.3: judges disagree)', () => {
  it('settles a disputed score with a required note', async () => {
    const { user, backend } = renderApp(wsPath('/points/P0002'));
    await screen.findByRole('heading', { level: 1 });
    const c = screen.getByTestId('dim-C');
    await user.click(within(c).getByTitle(/./));
    await user.click(within(c).getByRole('button', { name: 'Review this score' }));
    const dialog = await screen.findByRole('dialog', { name: /Review the .* score/ });
    expect(within(dialog).getByText(/Metric missing\./)).toBeTruthy();
    const save = within(dialog).getByRole('button', { name: 'Save review' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    await user.click(within(dialog).getByRole('radio', { name: 'Set my own score' }));
    const value = within(dialog).getByLabelText('Score (0–5)');
    await user.clear(value);
    await user.type(value, '3');
    await user.type(within(dialog).getByLabelText(/Why \(required/), 'The metric is in the appendix.');
    await user.click(save);
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points\/P0002\/scores\/C\/review$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/points\/P0002\/scores\/C\/review$/)[0]!.body).toMatchObject({
      value: 3,
      note: 'The metric is in the appendix.',
    });
    expect(await screen.findByTestId('review-line-C')).toBeTruthy();
    expect(screen.getByTestId('review-line-C').textContent).toMatch(/2\.7 → 3/);
  });
});

describe('legacy scores (plan §5.20)', () => {
  it('shows the re-score estimate before starting the job', async () => {
    const { user, backend } = renderApp(wsPath('/points'));
    const notice = await screen.findByTestId('legacy-notice');
    await user.click(within(notice).getByRole('button', { name: 'Re-score' }));
    const dialog = await screen.findByRole('dialog', { name: 'Re-score with the current rubric' });
    expect((await within(dialog).findByTestId('rescore-summary')).textContent).toMatch(/1 point will be re-scored/);
    expect(requestsTo(backend, 'POST', /\/points:rescore$/)[0]!.body).toMatchObject({ dry_run: true });
    await user.click(within(dialog).getByTestId('rescore-start'));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points:rescore$/)).toHaveLength(2));
    expect(requestsTo(backend, 'POST', /\/points:rescore$/)[1]!.body).toMatchObject({ ids: ['P0007'], dry_run: false });
  });
});

/** A mock backend whose exploration has ended (a running one verifies queued points itself). */
function idleBackend() {
  const backend = createMockBackend();
  for (const job of backend.state.jobs) if (job.kind === 'explore') job.state = 'completed';
  return backend;
}

describe('batch actions on the list', () => {
  it('verifies the ticked points in one job at the chosen depth', async () => {
    const { user, backend } = renderApp(wsPath('/points?view=list'), { backend: idleBackend() });
    await screen.findByTestId('row-P0002');
    await user.click(screen.getByRole('checkbox', { name: /P0002/ }));
    await user.click(screen.getByRole('checkbox', { name: /P0007/ }));
    const bar = screen.getByTestId('pack-selection');
    await user.selectOptions(within(bar).getByLabelText('Verification depth'), 'deep');
    await user.click(within(bar).getByTestId('batch-verify'));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points:verify$/)).toHaveLength(1));
    // each point is queued first (refusals are per point), then ONE job takes them all
    expect(requestsTo(backend, 'POST', /\/points\/P0002\/verify$/)).toHaveLength(1);
    expect(requestsTo(backend, 'POST', /\/points\/P0007\/verify$/)).toHaveLength(1);
    expect(requestsTo(backend, 'POST', /\/points:verify$/)[0]!.body).toEqual({ ids: ['P0002', 'P0007'], depth: 'deep' });
    expect(await screen.findByText(/Verifying 2 points in job/)).toBeTruthy();
  });

  it('leaves the points to a running exploration and lists the refusals per point', async () => {
    const { user, backend } = renderApp(wsPath('/points?view=list'));
    await screen.findByTestId('row-P0002');
    await user.click(screen.getByRole('checkbox', { name: /P0002/ }));
    await user.click(screen.getByRole('checkbox', { name: /P0007/ }));
    // P0007 was concluded elsewhere meanwhile: the server refuses to queue it
    backend.state.points.find((p) => p.id === 'P0007')!.status = 'rejected';
    backend.state.points.find((p) => p.id === 'P0007')!.reasoning_reviews = [];
    await user.click(within(screen.getByTestId('pack-selection')).getByTestId('batch-verify'));
    const refused = await screen.findByTestId('batch-refused');
    expect(within(refused).getByText('P0007')).toBeTruthy();
    expect(await screen.findByText(/The running exploration J0003 verifies 1 point/)).toBeTruthy();
    expect(requestsTo(backend, 'POST', /\/points:verify$/)).toHaveLength(0);
    expect(backend.state.points.find((p) => p.id === 'P0002')!.status).toBe('queued');
  });

  it('archives the ticked points only after a confirmation', async () => {
    const { user, backend } = renderApp(wsPath('/points?view=list'));
    await screen.findByTestId('row-P0002');
    await user.click(screen.getByRole('checkbox', { name: /P0002/ }));
    await user.click(within(screen.getByTestId('pack-selection')).getByTestId('batch-archive'));
    const dialog = await screen.findByRole('dialog', { name: 'Archive 1 point?' });
    expect(requestsTo(backend, 'POST', /\/archive$/)).toHaveLength(0);
    await user.click(within(dialog).getByRole('button', { name: 'Archive 1' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points\/P0002\/archive$/)).toHaveLength(1));
    await waitFor(() => expect(backend.state.points.find((p) => p.id === 'P0002')!.status).toBe('archived'));
    expect(await screen.findByText('1 point archived.')).toBeTruthy();
  });

  it('gives every ticked point the reason and the block', async () => {
    const { user, backend } = renderApp(wsPath('/points?view=list'));
    await screen.findByTestId('row-P0002');
    // P0005 failed the check: one ordinary point among them is enough for the choice
    for (const id of ['P0002', 'P0005']) await user.click(screen.getByRole('checkbox', { name: new RegExp(id) }));
    await user.click(screen.getByTestId('batch-archive'));
    const dialog = await screen.findByRole('dialog', { name: 'Archive 2 points?' });
    await user.type(within(dialog).getByLabelText('Why? (one sentence, optional)'), 'not my direction');
    await user.click(within(dialog).getByRole('button', { name: 'Archive, never suggest again' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/archive$/)).toHaveLength(2));
    for (const request of requestsTo(backend, 'POST', /\/archive$/)) expect(request.body).toMatchObject({ reason: 'not my direction', negative_memory: true });
    await waitFor(() => expect(screen.queryByTestId('pack-selection')).toBeNull());
    expect(await screen.findByText('2 points archived. They are not suggested again; the same idea in completely different words can still come up.')).toBeTruthy();
  });

  it('offers no block when every ticked point failed the check', async () => {
    const { user } = renderApp(wsPath('/points?view=list'));
    await screen.findByTestId('row-P0005');
    for (const id of ['P0005', 'P0009']) await user.click(screen.getByRole('checkbox', { name: new RegExp(id) }));
    await user.click(screen.getByTestId('batch-archive'));
    const dialog = await screen.findByRole('dialog', { name: 'Archive 2 points?' });
    expect(within(dialog).getByText(/^These research points did not pass Orange's check/)).toBeTruthy();
    expect(within(dialog).queryByRole('button', { name: 'Archive, never suggest again' })).toBeNull();
  });
});

describe('verification depth of one point', () => {
  it('verifies at the depth picked from the ▾ menu; one click keeps the default', async () => {
    const { user, backend } = renderApp(wsPath('/points/P0002'), { backend: idleBackend() });
    await screen.findByRole('heading', { level: 1 });
    const toggle = screen.getByRole('button', { name: 'Choose how deeply to verify P0002' });
    expect(toggle.getAttribute('aria-haspopup')).toBe('menu');
    await user.click(toggle);
    expect(toggle.getAttribute('aria-expanded')).toBe('true');
    const menu = screen.getByRole('menu');
    expect(within(menu).getAllByRole('menuitem')).toHaveLength(3);
    // Escape closes it without verifying
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('menu')).toBeNull();
    await user.click(toggle);
    await user.click(within(screen.getByRole('menu')).getByRole('menuitem', { name: /Verify: Deep/ }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points:verify$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/points:verify$/)[0]!.body).toEqual({ ids: ['P0002'], depth: 'deep' });
  });

  it('verifies at the project default with one click', async () => {
    const { user, backend } = renderApp(wsPath('/points/P0007'), { backend: idleBackend() });
    await screen.findByRole('heading', { level: 1 });
    await user.click(screen.getByRole('button', { name: /^Verify P0007/ }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points:verify$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/points:verify$/)[0]!.body).toEqual({ ids: ['P0007'] });
  });
});

describe('work stages on the board', () => {
  it('labels points in progress with their stage', async () => {
    const backend = createMockBackend();
    const p = backend.state.points.find((x) => x.id === 'P0006')!;
    p.status = 'in_progress';
    p.stage = 'writing';
    renderApp(wsPath('/points'), { backend });
    const card = await screen.findByTestId('card-P0006');
    expect(within(card).getByText('Writing')).toBeTruthy();
  });
});
