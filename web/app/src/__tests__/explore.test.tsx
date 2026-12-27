import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createIntl } from 'react-intl';
import { messagesFor } from '../i18n/catalogs';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { createMockBackend } from '../mocks/backend';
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
    expect(await screen.findByTestId('job-J0006')).toBeTruthy();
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
  it('has no GPU-hour field, shows the honest depth hint, sends sleep consent and shows "already running" as itself', async () => {
    const { user, backend } = renderApp(wsPath('/explore/J0003'));
    await screen.findByTestId('job-J0003');
    await user.click(screen.getByRole('button', { name: 'Start exploration' }));
    const dialog = await screen.findByRole('dialog', { name: 'Start an exploration window' });
    // Orange does not run experiments: no GPU-hour field, and the standard hint says so
    expect(within(dialog).queryByLabelText(/GPU-hour limit/)).toBeNull();
    expect(within(dialog).getByText(/Orange does not run experiments/)).toBeTruthy();
    await user.click(within(dialog).getByLabelText(/Keep this computer awake during the window/));
    await user.click(within(dialog).getByRole('button', { name: 'Start' }));
    const alert = await within(dialog).findByRole('alert');
    // errors.job.already_running (domain catalog) wins over the web fallback copy; it no longer says
    // "pause it" (a paused or interrupted exploration blocks a new one just the same)
    expect(alert.textContent).toBe(message('en', 'errors.job.already_running'));
    expect(alert.textContent).toMatch(/Resume it, or cancel it/);
    const params = requestsTo(backend, 'POST', /\/jobs$/)[0]?.body as { params: Record<string, unknown> };
    expect(params.params).toMatchObject({ prevent_sleep: true });
    expect(params.params).not.toHaveProperty('gpu_hours');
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

/** A catalog message formatted like the UI does (robust to copy changes in other areas' catalogs). */
function message(locale: 'en' | 'zh-CN', id: string, values?: Record<string, string | number>): string {
  return createIntl({ locale, messages: messagesFor(locale) }).formatMessage({ id }, values);
}

describe('explore panel: stable keys and orphaned jobs', () => {
  it('renders phase and agent activities from their keys (args), falling back to the free text', async () => {
    const { backend } = renderApp(wsPath('/explore/J0003'));
    const agents = await screen.findByTestId('job-agents');
    // activity_key + args win over the free text in the agent language …
    expect(within(agents).getByText(message('en', 'explore.activity.screening', { cards: 4 }))).toBeTruthy();
    expect(within(agents).queryByText('Neuheit von 4 Karten wird geprüft')).toBeNull();
    // … an unknown key or no key falls back to the text the server sent
    expect(within(agents).getByText('Scoring 3 candidates')).toBeTruthy();
    expect(within(agents).getByText('Reading 12 papers on Paris-law surrogates')).toBeTruthy();
    expect(screen.getByTestId('job-phase').textContent).toBe(message('en', 'explore.phase.scoring'));

    await waitFor(() => expect(backend.sources.size).toBe(1));
    backend.emit('job.progress', 'J0003', {
      state: 'running',
      progress: {
        phase: 'round_completed',
        agents: [
          { role: 'venue_assessor', activity_key: 'reporting', activity: 'Bericht wird geschrieben' },
          // args missing for a message that needs them: the free text is shown instead of a broken message
          { role: 'judge', activity_key: 'scoring', activity: 'Scoring P0012' },
        ],
      },
    });
    await waitFor(() => expect(screen.getByTestId('job-phase').textContent).toBe(message('en', 'explore.phase.round_completed')));
    expect(screen.getByText(message('en', 'explore.activity.reporting'))).toBeTruthy();
    expect(screen.getByText('Scoring P0012')).toBeTruthy();
  });

  it('localizes phase and activities in zh-CN', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    renderApp(wsPath('/explore/J0003'), { locale: 'zh-CN' });
    expect((await screen.findByTestId('job-phase')).textContent).toBe(message('zh-CN', 'explore.phase.scoring'));
    expect(screen.getByText(message('zh-CN', 'explore.activity.screening', { cards: 4 }))).toBeTruthy();
  });

  it('explains an orphaned job and offers Resume and Cancel (not Pause)', async () => {
    const { user, backend } = renderApp(wsPath('/explore/J0004'));
    const view = await screen.findByTestId('job-J0004');
    expect(within(view).getByTestId('job-orphaned').textContent).toBe(message('en', 'errors.jobs.orphaned'));
    expect(within(view).getAllByText('Interrupted').length).toBeGreaterThan(0);
    expect(within(view).queryByRole('button', { name: 'Pause' })).toBeNull();
    expect(within(view).getByRole('button', { name: 'Cancel job' })).toBeTruthy();
    await user.click(within(view).getByRole('button', { name: 'Resume' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/jobs\/J0004\/resume$/)).toHaveLength(1));
    await waitFor(() => expect(within(screen.getByTestId('job-J0004')).getAllByText('Running').length).toBeGreaterThan(0));
    expect(screen.queryByTestId('job-orphaned')).toBeNull();
  });

  it('an orphaned exploration counts as active: it is listed on the overview and can be cancelled', async () => {
    const backend = createMockBackend();
    const j = backend.state.jobs.find((x) => x.id === 'J0003')!;
    j.state = 'orphaned';
    j.reason = 'jobs.orphaned';
    const { user } = renderApp(wsPath('/explore/J0003'), { backend });
    const view = await screen.findByTestId('job-J0003');
    await user.click(within(view).getByRole('button', { name: 'Cancel job' }));
    const confirm = await screen.findByRole('dialog', { name: 'Cancel job J0003?' });
    expect(within(confirm).queryByRole('button', { name: 'Pause instead' })).toBeNull();
    await user.click(within(confirm).getByRole('button', { name: 'Cancel for good' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/jobs\/J0003\/cancel$/)).toHaveLength(1));
  });
});

describe('explore panel: one-shot jobs', () => {
  it('shows no rounds for a domain scan and the live open-question count', async () => {
    renderApp(wsPath('/explore/J0001'));
    // a finished job shows its state, not the phase of its last progress event
    expect((await screen.findByTestId('job-phase')).textContent).toBe(message('en', 'web.jobs.state.completed'));
    expect(screen.queryByTestId('job-round')).toBeNull();
    // the scan reported 0 open questions when it finished; the workspace has 3 now
    await waitFor(() => expect(screen.getByTestId('stat-questions').textContent).toBe('3'));
  });
});
