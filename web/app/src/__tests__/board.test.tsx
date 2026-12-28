import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('research point board', () => {
  it('renders kanban columns by status with archived hidden by default', async () => {
    const { user } = renderApp(wsPath('/points'));
    const verified = await screen.findByTestId('column-verified');
    expect(within(verified).getByText(/Physics-consistent neural operator/)).toBeTruthy();
    expect(within(screen.getByTestId('column-candidate')).getByText(/Graph neural surrogate/)).toBeTruthy();
    expect(screen.queryByTestId('column-archived')).toBeNull();
    expect(screen.queryByText(/creep in nickel superalloys/)).toBeNull();
    // the reasoning-verified point carries its badge
    expect(within(screen.getByTestId('card-P0001')).getByText('Verified (reasoning)')).toBeTruthy();

    await user.click(screen.getByLabelText('Show archived'));
    expect(await screen.findByText(/creep in nickel superalloys/)).toBeTruthy();
    expect(screen.getByTestId('column-archived')).toBeTruthy();
  });

  it('list view shows the §5.3.1 columns, sorted by pin then composite', async () => {
    renderApp(wsPath('/points?view=list'));
    const row = await screen.findByTestId('row-P0001');
    const headers = screen.getAllByRole('columnheader').map((h) => h.textContent);
    expect(headers).toEqual([
      '', // the "tick all" checkbox (writing package of several points)
      'ID',
      'Title',
      'Origin',
      'Status',
      'Conclusion',
      'Composite (primary target)',
      'Highest target reached',
      'Cost',
      'Actions',
    ]);
    expect(within(row).getByText('64')).toBeTruthy();
    expect(await within(row).findByText('CAS Q2')).toBeTruthy(); // first "meets" target (name from GET /venues)
    const ids = screen.getAllByTestId(/^row-/).map((r) => r.getAttribute('data-testid'));
    expect(ids[0]).toBe('row-P0001'); // pinned first
    expect(ids[1]).toBe('row-P0006'); // highest composite
  });

  it('filters by text and needs-input', async () => {
    const { user } = renderApp(wsPath('/points?view=list'));
    await screen.findByTestId('row-P0001');
    await user.click(screen.getByLabelText('Needs my input'));
    await waitFor(() => expect(screen.getAllByTestId(/^row-/).map((r) => r.dataset.testid)).toEqual(['row-P0003']));
    await user.click(screen.getByLabelText('Needs my input'));
    await user.type(screen.getByLabelText('Search'), 'DeepONet');
    await waitFor(() => expect(screen.getAllByTestId(/^row-/).map((r) => r.dataset.testid)).toEqual(['row-P0004']));
  });

  it('runs an action with the revision and the client header', async () => {
    const { user, backend } = renderApp(wsPath('/points'));
    await screen.findByTestId('card-P0002');
    await user.click(screen.getByRole('button', { name: /Verify P0002/ }));
    await waitFor(() => expect(within(screen.getByTestId('column-queued')).getByText(/Graph neural surrogate/)).toBeTruthy());
    const [req] = requestsTo(backend, 'POST', /\/points\/P0002\/verify$/);
    expect(req?.body).toEqual({ revision: 1 });
    expect(req?.headers.get('X-Orange-Client')).toBe('web');
    expect(await screen.findByText('P0002 queued for verification.')).toBeTruthy();
  });

  it('shows a 409 conflict as "changed elsewhere — refresh" and recovers after refresh', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/points'), { backend });
    const card = await screen.findByTestId('card-P0002');
    // Someone else (CLI / agent) edits the point: the UI still holds revision 1.
    backend.state.points.find((p) => p.id === 'P0002')!.revision = 2;

    await user.click(within(card).getByRole('button', { name: /Pin P0002/ }));
    const alert = await within(screen.getByTestId('card-P0002')).findByRole('alert');
    expect(alert.textContent).toMatch(/changed elsewhere/);
    expect(requestsTo(backend, 'POST', /\/points\/P0002\/pin$/)[0]?.body).toEqual({ revision: 1 });

    await user.click(within(alert).getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect(within(screen.getByTestId('card-P0002')).queryByRole('alert')).toBeNull());
    await user.click(within(screen.getByTestId('card-P0002')).getByRole('button', { name: /Pin P0002/ }));
    await waitFor(() => expect(within(screen.getByTestId('card-P0002')).getByRole('button', { name: /Unpin P0002/ })).toBeTruthy());
    expect(requestsTo(backend, 'POST', /\/points\/P0002\/pin$/).at(-1)?.body).toEqual({ revision: 2 });
  });
});

describe('board: §5.3.1 list details', () => {
  it('shows costs in the project currency, marks legacy scores and ranks them after current ones', async () => {
    renderApp(wsPath('/points?view=list'));
    const p6 = await screen.findByTestId('row-P0006');
    // 6.75 USD × 7.2 = 48.60 CNY — the same figure as budget.by_point
    expect(await within(p6).findByText('CN¥48.60')).toBeTruthy();
    const p7 = screen.getByTestId('row-P0007');
    expect(within(p7).getByText('Old rubric')).toBeTruthy();
    const ids = screen.getAllByTestId(/^row-/).map((r) => r.dataset.testid);
    // P0007 (41, legacy) ranks below P0009 (36, current) and every other current score
    expect(ids.indexOf('row-P0007')).toBeGreaterThan(ids.indexOf('row-P0009'));
    expect(document.title).toBe('Research points · Neural operators for structural mechanics · Orange');
  });

  it('flags judge disagreement on cards and labels the composite visibly', async () => {
    renderApp(wsPath('/points'));
    const card = await screen.findByTestId('card-P0002');
    expect(within(card).getByText('Judges disagree')).toBeTruthy();
    expect(within(card).getByTestId('composite-P0002').textContent).toBe('Score51');
    expect(screen.getByRole('region', { name: /Research point board/ })).toBeTruthy();
  });

  it('includes a non-stale concluded point with revision_pending in batch verification selection', async () => {
    const backend = createMockBackend();
    backend.state.jobs = backend.state.jobs.filter((j) => j.kind !== 'explore');
    backend.state.points.find((p) => p.id === 'P0005')!.revision_pending = true; // rejected, non-stale
    const { user } = renderApp(wsPath('/points?view=list'), { backend });
    await screen.findByTestId('row-P0005');
    // Tick P0005 (rejected + revision_pending) and P0009 (below_bar, not stale, no pending revision)
    await user.click(screen.getByRole('checkbox', { name: 'Tick P0005' }));
    await user.click(screen.getByRole('checkbox', { name: 'Tick P0009' }));
    const batchBtn = screen.getByTestId('batch-verify') as HTMLButtonElement;
    expect(batchBtn.disabled).toBe(false);
    expect(batchBtn.textContent).toContain('1');

    await user.click(batchBtn);
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points:verify$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/points\/P0005\/verify$/)).toHaveLength(1);
    expect(requestsTo(backend, 'POST', /\/points\/P0009\/verify$/)).toHaveLength(0);
    expect(requestsTo(backend, 'POST', /\/points:verify$/)[0]?.body).toEqual({ ids: ['P0005'] });
    expect(backend.state.points.find((p) => p.id === 'P0005')!.status).toBe('queued');
  });
});
