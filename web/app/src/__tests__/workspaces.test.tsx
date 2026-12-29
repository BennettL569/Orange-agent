import { act, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { qk } from '../api/keys';
import { createMockBackend } from '../mocks/backend';
import * as fx from '../mocks/fixtures';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('WorkspacesPage removal and missing hint', () => {
  it('shows a hint on missing-folder rows and removes a project with confirmation, notice, and home_cache', async () => {
    const backend = createMockBackend();
    backend.state.workspaces[0]!.cache_location = 'home';
    const { user, queryClient } = renderApp('/', { backend });

    // Missing-folder row shows badge and hint text
    await screen.findByText('Old thesis notes');
    expect(screen.getByText('Folder missing')).toBeTruthy();
    expect(screen.getByText(/moved or deleted/i)).toBeTruthy();

    // Seed workspace-scoped queries to verify removeQueries clears them on removal
    queryClient.setQueryData(qk.summary(fx.WS_ID), { id: fx.WS_ID });

    // Accessible button name includes the project name
    const removeBtn = screen.getByRole('button', { name: /Remove .*Neural operators for structural mechanics/i });
    await user.click(removeBtn);

    const dialog = await screen.findByRole('dialog');
    expect(dialog.textContent).toContain('~/research/neural-operators');
    expect(dialog.textContent).toMatch(/no files?.*deleted/i);

    await user.click(within(dialog).getByRole('button', { name: /Remove from list/i }));

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).toBeNull();
    });
    expect(requestsTo(backend, 'DELETE', new RegExp(`/workspaces/${fx.WS_ID}$`))).toHaveLength(1);
    expect(queryClient.getQueryData(qk.summary(fx.WS_ID))).toBeUndefined();

    // Row is gone and a role=status notice tells how to bring it back and where home_cache was left
    await waitFor(() => {
      expect(screen.queryByRole('link', { name: 'Neural operators for structural mechanics' })).toBeNull();
    });
    const status = await screen.findByRole('status');
    expect(status.textContent).toContain(`~/.orange/workspaces/${fx.WS_ID}`);
    expect(status.textContent).toMatch(/open the folder again/i);
  });

  it('shows refusal errors (active jobs) inside the confirmation dialog', async () => {
    const backend = createMockBackend();
    backend.state.history.activeJobs = ['J0007'];
    const { user } = renderApp('/', { backend });

    const removeBtn = await screen.findByRole('button', { name: /Remove .*Neural operators for structural mechanics/i });
    await user.click(removeBtn);
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: /Remove from list/i }));

    const alert = await within(dialog).findByRole('alert');
    expect(alert.textContent).toContain('J0007');
    expect(screen.getByRole('dialog')).toBeTruthy();
  });

  it('refreshes the list quietly when DELETE returns 404 (already removed in another tab)', async () => {
    const backend = createMockBackend();
    const { user } = renderApp('/', { backend });

    const removeBtn = await screen.findByRole('button', { name: /Remove .*Old thesis notes/i });
    // Simulate another tab removing it before confirmation
    backend.state.workspaces = backend.state.workspaces.filter((w) => w.name !== 'Old thesis notes');

    await user.click(removeBtn);
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: /Remove from list/i }));

    await waitFor(() => {
      expect(screen.queryByRole('dialog')).toBeNull();
      expect(screen.queryByText('Old thesis notes')).toBeNull();
    });
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('WorkspaceLayout other-tab removal panel', () => {
  it('replaces page content with a removed-project panel when SSE closes after removal in another tab', async () => {
    const backend = createMockBackend();
    renderApp(wsPath('/points'), { backend });

    // Confirm the points page loaded and SSE is open
    await screen.findByText('Neural operators for structural mechanics');
    await waitFor(() => {
      expect(backend.sources.size).toBeGreaterThan(0);
    });

    // Simulate another tab removing the workspace on the server
    backend.state.workspaces = backend.state.workspaces.filter((w) => w.id !== fx.WS_ID);
    act(() => {
      for (const s of Array.from(backend.sources)) {
        s.readyState = 2;
        s.onerror?.(new Event('error'));
      }
    });

    // Layout replaces the page content with a panel and a link back to the workspace list
    const link = await screen.findByRole('link', { name: /workspaces/i });
    expect(link.getAttribute('href')).toBe('/');
    expect(screen.getByText(/no longer on the list/i)).toBeTruthy();
    expect(requestsTo(backend, 'POST', /\/workspaces$/)).toHaveLength(0);
  });

  it('shows the missing-folder message when summary fails with details.missing', async () => {
    const backend = createMockBackend();
    backend.state.workspaces[0]!.missing = true;
    renderApp(wsPath('/points'), { backend });

    const link = await screen.findByRole('link', { name: /workspaces/i });
    expect(link.getAttribute('href')).toBe('/');
    expect(screen.getByText(/folder.*missing/i)).toBeTruthy();
  });
});
