/** Regressions from the acceptance run (integrator pass). */
import { renderHook, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { Job } from '@orange/sdk';
import { allowedActions, batchVerifiable, blockedReason } from '../lib/points';
import { createMockBackend } from '../mocks/backend';
import { historyReason } from '../pages/PointDetailPage';
import { isMultiChoice, scopeAnswerBody } from '../pages/InboxPage';
import { isUsablePath } from '../pages/WorkspacesPage';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';
import { WS_ID } from '../mocks/fixtures';

const noExploration = () => {
  const backend = createMockBackend();
  backend.state.jobs = backend.state.jobs.filter((j) => j.kind !== 'explore');
  return backend;
};

describe('Verify starts a verification when no exploration runs', () => {
  it('queues the point, then POSTs …/points:verify for it', async () => {
    const backend = noExploration();
    const { user } = renderApp(wsPath('/points'), { backend });
    const card = await screen.findByTestId('card-P0002');
    await user.click(within(card).getByRole('button', { name: /Verify P0002/ }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points:verify$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/points:verify$/)[0]?.body).toEqual({ ids: ['P0002'] });
    expect(backend.state.jobs.some((j) => j.kind === 'verify' && (j.params.point_ids as string[]).includes('P0002'))).toBe(true);
  });

  it('leaves it to a running exploration', async () => {
    const { user, backend } = renderApp(wsPath('/points'));
    const card = await screen.findByTestId('card-P0002');
    await user.click(within(card).getByRole('button', { name: /Verify P0002/ }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/points\/P0002\/verify$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/points:verify$/)).toHaveLength(0);
  });

  it('offers Verify for a waiting queued point and for a stale conclusion', () => {
    expect(allowedActions({ status: 'queued', pinned: false, flags: {} })).toContain('verify');
    expect(allowedActions({ status: 'verified', pinned: false, flags: {} })).not.toContain('verify');
    expect(allowedActions({ status: 'verified', pinned: false, flags: { stale: true } })).toContain('verify');
    expect(allowedActions({ status: 'rejected', pinned: false, flags: { stale: true } })).toContain('verify');
    expect(allowedActions({ status: 'queued', pinned: false, flags: { needs_input: true } })).not.toContain('verify');
  });

  it('offers Verify and batch selection for a non-stale concluded point with a pending revision', () => {
    for (const status of ['rejected', 'below_bar', 'verified'] as const) {
      expect(allowedActions({ status, pinned: false, flags: {} })).not.toContain('verify');
      expect(batchVerifiable({ status, pinned: false, flags: {} })).toBe(false);
      expect(allowedActions({ status, pinned: false, flags: {}, revision_pending: true })).toContain('verify');
      expect(batchVerifiable({ status, pinned: false, flags: {}, revision_pending: true })).toBe(true);
      expect(allowedActions({ status, pinned: false, flags: { paused: true }, revision_pending: true })).not.toContain('verify');
      expect(blockedReason({ status, pinned: false, flags: { paused: true }, revision_pending: true })).toBe('paused');
      expect(batchVerifiable({ status, pinned: false, flags: { needs_input: true }, revision_pending: true })).toBe(false);
    }
  });
});

describe('explore panel', () => {
  it('translates a failed job whose error is a code (direction.empty)', async () => {
    const backend = createMockBackend();
    const failed: Job = {
      id: 'J0009',
      kind: 'explore',
      state: 'failed',
      reason: 'direction_missing',
      error: 'direction.empty',
      params: {},
      progress: null,
      has_report: false,
      created_at: '2026-11-28T00:00:00Z',
    };
    backend.state.jobs.unshift(failed);
    renderApp(wsPath('/explore/J0009'), { backend });
    const problem = await screen.findByTestId('job-problem');
    expect(problem.textContent).toMatch(/There is no research direction yet/);
    // no report section for a job without a report (it was a 404)
    expect(screen.queryByRole('button', { name: 'Show report' })).toBeNull();
  });
});

describe('localized texts from server codes', () => {
  it('renders history reason codes and keeps free text', async () => {
    const { useT } = await import('../i18n/useT');
    const { AppProviders, createQueryClient } = await import('../AppProviders');
    const { createClient } = await import('@orange/sdk');
    const backend = createMockBackend();
    const { result } = renderHook(() => useT(), {
      wrapper: ({ children }) => (
        <AppProviders
          services={{ client: createClient({ fetch: backend.fetch }), eventSource: backend.eventSource }}
          queryClient={createQueryClient()}
          initialLocale="zh-CN"
        >
          {children}
        </AppProviders>
      ),
    });
    const text = historyReason('passed,mve_fallback_reasoning', result.current);
    expect(text).not.toMatch(/passed|mve_fallback/);
    expect(historyReason('selected', result.current)).not.toBe('selected');
    expect(historyReason('duplicates the group project, see notes', result.current)).toBe('duplicates the group project, see notes');
    expect(result.current.roleLabel('verifier')).toBe('验证者');
  });
});

describe('scope questions take several sub-directions', () => {
  it('builds "1,3" for several options and a plain choice for one', () => {
    const options = ['Solver acceleration', 'Synthetic data', 'Reduce cost'];
    expect(scopeAnswerBody(options, [2, 0], '')).toEqual({ answer: '1,3' });
    expect(scopeAnswerBody(options, [0, 2], 'speed first')).toEqual({ answer: '1,3 — speed first' });
    expect(scopeAnswerBody(options, [1], '')).toEqual({ answer: 'Synthetic data', option_index: 1 });
    expect(scopeAnswerBody(options, [], 'something else')).toEqual({ answer: 'something else' });
    expect(isMultiChoice({ category: 'scope', options })).toBe(true);
    expect(isMultiChoice({ category: 'metric', options })).toBe(false);
  });
});

describe('workspaces page', () => {
  it('refuses a relative folder path before asking the server', async () => {
    const { user, backend } = renderApp('/');
    await user.type(await screen.findByLabelText('Folder path'), 'research/x');
    await user.click(screen.getByRole('button', { name: 'Open' }));
    expect(await screen.findByTestId('path-not-absolute')).toBeTruthy();
    expect(requestsTo(backend, 'POST', /^\/workspaces$/)).toHaveLength(0);
    expect(isUsablePath('~/research/x') && isUsablePath('/Users/me/x') && isUsablePath('C:\\data')).toBe(true);
  });

  it('lists orphaned jobs and abandons one', async () => {
    const backend = createMockBackend();
    backend.addOrphan({
      workspace_id: WS_ID,
      job_id: 'J0007',
      workspace_path: '/Volumes/ext/ws',
      workflow_id: `${WS_ID}:J0007:1`,
      kind: 'explore',
      since: '2026-11-28T00:00:00Z',
      decision: null,
    });
    const { user } = renderApp('/', { backend });
    const list = await screen.findByTestId('orphaned-jobs');
    expect(within(list).getByText('/Volumes/ext/ws')).toBeTruthy();
    await user.click(within(list).getByRole('button', { name: 'Abandon' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /^\/jobs\/orphaned\/[^/]+\/J0007\/abandon$/)).toHaveLength(1));
    await waitFor(() => expect(screen.queryByTestId('orphaned-jobs')).toBeNull());
  });
});

describe('settings', () => {
  it('says so when the server runs in demo mode', async () => {
    const backend = createMockBackend();
    (backend.state.routing as { demo?: boolean }).demo = true;
    renderApp(wsPath('/settings'), { backend });
    expect(await screen.findByTestId('routing-demo')).toBeTruthy();
  });

  it('shows the saved workspace UI language, not only the browser one', async () => {
    const backend = createMockBackend();
    backend.state.config.locale.ui_locale = 'zh-CN';
    renderApp(wsPath('/settings'), { backend, locale: 'en' });
    // the first "interface language" field is the workspace's (the app defaults come later)
    await waitFor(async () => {
      const [select] = (await screen.findAllByLabelText(/^(Interface language|界面语言)$/)) as HTMLSelectElement[];
      expect(select?.value).toBe('zh-CN');
    });
  });
});
