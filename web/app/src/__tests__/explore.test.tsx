import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('explore panel', () => {
  it('updates the live job view from an SSE job.progress event (no refetch)', async () => {
    const { backend } = renderApp(wsPath('/explore/J0003'));
    expect((await screen.findByTestId('job-round')).textContent).toBe('Round 3 of 10');
    expect(screen.getByTestId('stat-added').textContent).toBe('4');
    expect(screen.getByText('Reading 12 papers on Paris-law surrogates')).toBeTruthy();
    await waitFor(() => expect(backend.sources.size).toBe(1));
    const jobFetches = requestsTo(backend, 'GET', /\/jobs\/J0003$/).length;

    backend.emit('job.progress', 'J0003', {
      state: 'running',
      progress: {
        round: 4,
        phase: 'verifying',
        points_added: 5,
        spent: 44.5,
        agents: [{ role: 'novelty_critic', activity: 'Checking P0011 against 9 papers' }],
      },
    });

    await waitFor(() => expect(screen.getByTestId('job-round').textContent).toBe('Round 4 of 10'));
    expect(screen.getByTestId('stat-added').textContent).toBe('5');
    expect(screen.getByTestId('job-phase').textContent).toBe('Verifying');
    expect(screen.getByText('Checking P0011 against 9 papers')).toBeTruthy();
    expect(screen.getByTestId('job-spend').textContent).toMatch(/44\.50.*50\.00/);
    expect(requestsTo(backend, 'GET', /\/jobs\/J0003$/).length).toBe(jobFetches);
  });

  it('cancels a running job and starts a new exploration from the dialog', async () => {
    const { user, backend } = renderApp(wsPath('/explore/J0003'));
    const view = await screen.findByTestId('job-J0003');
    await user.click(within(view).getByRole('button', { name: 'Cancel job' }));
    // a multi-hour paid window is not ended by one click: confirm first
    const confirm = await screen.findByRole('dialog', { name: 'Cancel job J0003?' });
    expect(requestsTo(backend, 'POST', /\/jobs\/J0003\/cancel$/)).toHaveLength(0);
    await user.click(within(confirm).getByRole('button', { name: 'Cancel for good' }));
    await waitFor(() => expect(within(screen.getByTestId('job-J0003')).getAllByText('Cancelled').length).toBeGreaterThan(0));
    expect(requestsTo(backend, 'POST', /\/jobs\/J0003\/cancel$/)).toHaveLength(1);

    await user.click(screen.getByRole('button', { name: 'Start exploration' }));
    const dialog = await screen.findByRole('dialog', { name: 'Start an exploration window' });
    const hours = within(dialog).getByLabelText('Time window (hours)');
    await user.clear(hours);
    await user.type(hours, '4');
    await user.selectOptions(within(dialog).getByLabelText('Verification depth'), 'quick');
    await user.click(within(dialog).getByRole('button', { name: 'Start' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const [req] = requestsTo(backend, 'POST', /\/jobs$/);
    expect(req?.body).toEqual({ kind: 'explore', params: { hours: 4, budget: 50, max_rounds: 10, depth: 'quick', prevent_sleep: false } });
    expect(await screen.findByTestId('job-J0004')).toBeTruthy();
  });

  it('renders the markdown report safely (no raw HTML)', async () => {
    const { user, container } = renderApp(wsPath('/explore/J0001'));
    await user.click(await screen.findByRole('button', { name: 'Show report' }));
    expect(await screen.findByRole('heading', { name: /Domain scan — neural operators/ })).toBeTruthy();
    expect(screen.getByRole('table')).toBeTruthy();
    expect(container.querySelector('script')).toBeNull();
    expect(container.textContent).not.toMatch(/raw HTML is never rendered/);
  });
});

describe('explore panel: window, consent and errors', () => {
  it('sends GPU-hour limit and sleep consent, and shows "already running" as itself', async () => {
    const { user, backend } = renderApp(wsPath('/explore/J0003'));
    await screen.findByTestId('job-J0003');
    await user.click(screen.getByRole('button', { name: 'Start exploration' }));
    const dialog = await screen.findByRole('dialog', { name: 'Start an exploration window' });
    await user.type(within(dialog).getByLabelText('GPU-hour limit'), '10');
    await user.click(within(dialog).getByLabelText(/Keep this computer awake during the window/));
    await user.click(within(dialog).getByRole('button', { name: 'Start' }));
    const alert = await within(dialog).findByRole('alert');
    expect(alert.textContent).toBe('An exploration is already running in this workspace. Pause or cancel it first.');
    expect(requestsTo(backend, 'POST', /\/jobs$/)[0]?.body).toMatchObject({ params: { gpu_hours: 10, prevent_sleep: true } });
  });

  it('shows the time used of the window and announces only round/phase changes', async () => {
    const { backend } = renderApp(wsPath('/explore/J0003'));
    expect((await screen.findByTestId('job-time')).textContent).toMatch(/of 8 h/);
    expect(screen.getByTestId('job-agents').getAttribute('aria-live')).toBeNull();
    const announce = screen.getByTestId('job-announce');
    expect(announce.getAttribute('role')).toBe('status');
    expect(announce.textContent).toBe('Round 3 of 10, phase: Scoring');
    await waitFor(() => expect(backend.sources.size).toBe(1));
    backend.emit('job.progress', 'J0003', { progress: { agents: [{ role: 'judge', activity: 'Scoring P0012' }] } });
    await screen.findByText('Scoring P0012');
    expect(screen.getByTestId('job-announce').textContent).toBe('Round 3 of 10, phase: Scoring');
  });

  it('labels explorer sub-roles and resumes the event stream from the summary seq', async () => {
    const { backend } = renderApp(wsPath('/explore/J0003'));
    expect(await screen.findByText('Explorer (gaps)')).toBeTruthy();
    expect(screen.getByText('Explorer (transfer)')).toBeTruthy();
    await waitFor(() => expect(backend.sources.size).toBe(1));
    const [source] = [...backend.sources];
    expect(source!.url).toMatch(/\/events\?since=\d+$/); // GET /workspaces/{ws} → last_seq
  });
});
