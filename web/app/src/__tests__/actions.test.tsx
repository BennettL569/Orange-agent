import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('point actions: errors that are not stale revisions', () => {
  it('shows the real reason for a 409 point.invalid_transition (not "changed elsewhere")', async () => {
    const backend = createMockBackend();
    backend.failNext('POST', /\/points\/P0002\/verify$/, 409, 'point.invalid_transition', 'not allowed', {
      status: 'candidate',
      action: 'verify',
      reason: 'paused',
    });
    const { user } = renderApp(wsPath('/points'), { backend });
    const card = await screen.findByTestId('card-P0002');
    await user.click(within(card).getByRole('button', { name: /Verify P0002/ }));
    const alert = await within(screen.getByTestId('card-P0002')).findByRole('alert');
    expect(alert.textContent).toMatch(/The point is paused\. Resume it first\./);
    expect(alert.textContent).not.toMatch(/changed elsewhere/);
    expect(within(alert).queryByRole('button', { name: 'Refresh' })).toBeNull();
  });

  it('falls back to errors.<code> with the envelope details', async () => {
    const backend = createMockBackend();
    backend.failNext('POST', /\/points\/P0002\/pin$/, 409, 'point.invalid_transition', 'not allowed', { reason: 'no_such_reason' });
    const { user } = renderApp(wsPath('/points'), { backend });
    const card = await screen.findByTestId('card-P0002');
    await user.click(within(card).getByRole('button', { name: /Pin P0002/ }));
    const alert = await within(screen.getByTestId('card-P0002')).findByRole('alert');
    expect(alert.textContent).toMatch(/This action is not possible for the research point in its current status\./);
  });

  it('does not offer Verify on a point that needs input', async () => {
    renderApp(wsPath('/points'));
    const card = await screen.findByTestId('card-P0003');
    expect(within(card).queryByRole('button', { name: /^Verify P0003/ })).toBeNull();
    expect(within(card).getByRole('button', { name: /^Archive P0003/ })).toBeTruthy();
  });

  it('offers and runs Verify for a non-stale rejected point with a pending revision on board and detail', async () => {
    // Without a pending revision, non-stale rejected P0005 has no Verify button
    const plain = createMockBackend();
    plain.state.jobs = plain.state.jobs.filter((j) => j.kind !== 'explore');
    const first = renderApp(wsPath('/points'), { backend: plain });
    const plainCard = await screen.findByTestId('card-P0005');
    expect(within(plainCard).queryByRole('button', { name: /^Verify P0005/ })).toBeNull();
    first.unmount();

    // With a pending revision from the server, Verify is offered on the board card and succeeds
    const boardBackend = createMockBackend();
    boardBackend.state.jobs = boardBackend.state.jobs.filter((j) => j.kind !== 'explore');
    boardBackend.state.points.find((p) => p.id === 'P0005')!.revision_pending = true;
    const { user, unmount } = renderApp(wsPath('/points'), { backend: boardBackend });
    const card = await screen.findByTestId('card-P0005');
    await user.click(within(card).getByRole('button', { name: /^Verify P0005/ }));
    await waitFor(() => expect(requestsTo(boardBackend, 'POST', /\/points\/P0005\/verify$/)).toHaveLength(1));
    await waitFor(() => expect(boardBackend.state.points.find((p) => p.id === 'P0005')!.status).toBe('queued'));
    expect(requestsTo(boardBackend, 'POST', /\/points:verify$/)[0]?.body).toEqual({ ids: ['P0005'] });
    unmount();

    // Same on the point detail page (PointActions fed from GET /points/{pid})
    const detailBackend = createMockBackend();
    detailBackend.state.jobs = detailBackend.state.jobs.filter((j) => j.kind !== 'explore');
    detailBackend.state.points.find((p) => p.id === 'P0005')!.revision_pending = true;
    const detail = renderApp(wsPath('/points/P0005'), { backend: detailBackend });
    const verifyBtn = await screen.findByRole('button', { name: /^Verify P0005/ });
    await detail.user.click(verifyBtn);
    await waitFor(() => expect(requestsTo(detailBackend, 'POST', /\/points\/P0005\/verify$/)).toHaveLength(1));
    await waitFor(() => expect(detailBackend.state.points.find((p) => p.id === 'P0005')!.status).toBe('queued'));
  });
});

describe('selecting a verified point (plan §5.2)', () => {
  it('asks to confirm the direction and the primary target, then sends both', async () => {
    const { user, backend } = renderApp(wsPath('/points'));
    const card = await screen.findByTestId('card-P0001');
    await user.click(within(card).getByRole('button', { name: /Select P0001/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Select P0001' });
    expect(await within(dialog).findByText(/Neural-operator surrogates for structural mechanics/)).toBeTruthy();
    const submit = within(dialog).getByRole('button', { name: 'Select point' });
    expect((submit as HTMLButtonElement).disabled).toBe(true);
    // defaults to the configured primary target
    expect(((await within(dialog).findByRole('radio', { name: /CCF-B/ })) as HTMLInputElement).checked).toBe(true);
    await user.click(within(dialog).getByRole('radio', { name: /CAS Q2/ }));
    await user.click(within(dialog).getByLabelText('This is still my research direction.'));
    await user.click(submit);

    await waitFor(() => expect(within(screen.getByTestId('column-selected')).getByText(/Physics-consistent neural operator/)).toBeTruthy());
    const [req] = requestsTo(backend, 'POST', /\/points\/P0001\/select$/);
    expect(req?.body).toEqual({ revision: 5, direction_confirmed: true, primary_venue: 'cas-q2' });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('explains a refused selection with the core reason', async () => {
    const backend = createMockBackend();
    backend.failNext('POST', /\/points\/P0001\/select$/, 409, 'point.invalid_transition', 'x', { reason: 'primary_venue_missing' });
    const { user } = renderApp(wsPath('/points'), { backend });
    const card = await screen.findByTestId('card-P0001');
    await user.click(within(card).getByRole('button', { name: /Select P0001/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Select P0001' });
    await within(dialog).findByRole('radio', { name: /CCF-B/ });
    await user.click(within(dialog).getByLabelText('This is still my research direction.'));
    await user.click(within(dialog).getByRole('button', { name: 'Select point' }));
    const alert = await within(screen.getByTestId('card-P0001')).findByRole('alert');
    expect(alert.textContent).toMatch(/Choose the primary target venue when selecting a point\./);
  });
});

describe('adding a research point (plan §5.2.1)', () => {
  it('posts the one-sentence idea and opens the new point', async () => {
    const { user, backend, router } = renderApp(wsPath('/points'));
    await screen.findByTestId('card-P0001');
    await user.click(screen.getByRole('button', { name: '+ Add research point' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add a research point' });
    await user.type(within(dialog).getByLabelText('Your idea'), 'Neural operators for rolling-contact fatigue in rails');
    await user.type(within(dialog).getByLabelText('Related papers (optional)'), '10.1016/j.jcp.2018.10.045, arXiv:2010.08895');
    await user.click(within(dialog).getByRole('button', { name: 'Add' }));
    await waitFor(() => expect(router.state.location.pathname).toBe(wsPath('/points/P0014')));
    const [req] = requestsTo(backend, 'POST', /\/points$/);
    expect(req?.body).toEqual({
      idea: 'Neural operators for rolling-contact fatigue in rails',
      papers: ['10.1016/j.jcp.2018.10.045', 'arXiv:2010.08895'],
      draft: true,
    });
    expect(await screen.findByRole('heading', { level: 1, name: /rolling-contact fatigue/ })).toBeTruthy();
  });
});
