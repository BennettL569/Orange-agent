import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('StorageBanner', () => {
  it('does not render when there are no storage warnings', async () => {
    renderApp(wsPath(''));
    // Wait for workspace summary to finish loading
    await screen.findByText('Neural operators for structural mechanics');
    expect(screen.queryByTestId('storage-banner')).toBeNull();
  });

  it('shows the localized external-drive warning, moves the cache with pending state, and switches to the calm note', async () => {
    const backend = createMockBackend();
    backend.state.workspaces[0]!.storage_warnings = ['storage.external_drive'];
    backend.state.workspaces[0]!.cache_location = 'workspace';

    // Hold POST /cache/move briefly so we can assert the pending/disabled button state
    let releaseMove!: () => void;
    const origFetch = backend.fetch;
    backend.fetch = async (input, init) => {
      if ((init.method ?? 'GET').toUpperCase() === 'POST' && input.includes('/cache/move')) {
        await new Promise<void>((resolve) => {
          releaseMove = resolve;
        });
      }
      return origFetch(input, init);
    };

    const { user } = renderApp(wsPath(''), { backend });

    const banner = await screen.findByRole('region', { name: 'Storage warning' });
    expect(banner.textContent).toContain('This workspace is on an external or removable drive.');

    const moveBtn = within(banner).getByRole('button', { name: "Keep Orange's cache on this computer" });
    await user.click(moveBtn);

    // Pending / disabled state while request is in flight
    await waitFor(() => {
      const busyBtn = within(banner).getByRole('button', { name: 'Moving the cache…' }) as HTMLButtonElement;
      expect(busyBtn.disabled).toBe(true);
    });

    releaseMove();

    // Success toast + refetched summary replaces button with calm note
    await screen.findByText("Orange's cache is now kept on this computer.");
    const note = await within(banner).findByTestId('storage-cache-home');
    expect(note.getAttribute('role')).toBe('status');
    expect(note.textContent).toBe("Orange's cache is kept on this computer.");
    expect(within(banner).queryByRole('button', { name: /Keep Orange's cache/ })).toBeNull();

    const moves = requestsTo(backend, 'POST', /\/cache\/move$/);
    expect(moves).toHaveLength(1);
    expect(moves[0]?.body).toEqual({ to: 'home' });
  });

  it('shows the calm note and no button when cache_location is already home', async () => {
    const backend = createMockBackend();
    backend.state.workspaces[0]!.storage_warnings = ['storage.icloud'];
    backend.state.workspaces[0]!.cache_location = 'home';

    renderApp(wsPath(''), { backend });

    const banner = await screen.findByRole('region', { name: 'Storage warning' });
    expect(banner.textContent).toContain('This workspace is in iCloud Drive.');
    expect(within(banner).getByTestId('storage-cache-home').textContent).toBe("Orange's cache is kept on this computer.");
    expect(within(banner).queryByRole('button', { name: /Keep Orange's cache/ })).toBeNull();
  });

  it('hides the move button on read-only workspaces', async () => {
    const backend = createMockBackend();
    backend.state.workspaces[0]!.storage_warnings = ['storage.dropbox'];
    backend.state.workspaces[0]!.cache_location = 'workspace';
    backend.state.workspaces[0]!.read_only = true;

    renderApp(wsPath(''), { backend });

    const banner = await screen.findByRole('region', { name: 'Storage warning' });
    expect(banner.textContent).toContain('This workspace is in Dropbox.');
    expect(within(banner).queryByRole('button', { name: /Keep Orange's cache/ })).toBeNull();
  });

  it('renders workspace.jobs_active error when moving the cache while jobs run', async () => {
    const backend = createMockBackend();
    backend.state.workspaces[0]!.storage_warnings = ['storage.external_drive'];
    backend.state.workspaces[0]!.cache_location = 'workspace';
    backend.state.history.activeJobs = ['J0002'];

    const { user } = renderApp(wsPath(''), { backend });

    const banner = await screen.findByRole('region', { name: 'Storage warning' });
    await user.click(within(banner).getByRole('button', { name: "Keep Orange's cache on this computer" }));

    const alert = await within(banner).findByRole('alert');
    expect(alert.textContent).toBe('Stop or finish the active jobs first (J0002).');
  });

  it('can be hidden for the session and reappears in a new session', async () => {
    const backend = createMockBackend();
    backend.state.workspaces[0]!.storage_warnings = ['storage.network_fs'];

    const first = renderApp(wsPath(''), { backend });
    const banner = await screen.findByTestId('storage-banner');
    await first.user.click(within(banner).getByRole('button', { name: /Hide/ }));
    expect(screen.queryByTestId('storage-banner')).toBeNull();
    first.unmount();

    // Still hidden within the same browser session
    const second = renderApp(wsPath(''), { backend });
    await screen.findByText('Neural operators for structural mechanics');
    expect(screen.queryByTestId('storage-banner')).toBeNull();
    second.unmount();

    // New session: banner reappears
    window.sessionStorage.clear();
    renderApp(wsPath(''), { backend });
    expect(await screen.findByTestId('storage-banner')).toBeTruthy();
  });

  it('shows storage warnings when opening a workspace from WorkspacesPage', async () => {
    const backend = createMockBackend();
    backend.state.workspaces[0]!.storage_warnings = ['storage.google_drive'];

    const { user } = renderApp('/', { backend });
    await user.type(await screen.findByLabelText('Folder path'), '/Volumes/GDrive/project');
    await user.click(screen.getByRole('button', { name: 'Open' }));

    await waitFor(() => expect(requestsTo(backend, 'POST', /^\/workspaces$/)).toHaveLength(1));
    // Warning toast is shown alongside navigating into the workspace
    const matches = await screen.findAllByText(/This workspace is in Google Drive\./);
    expect(matches.length).toBeGreaterThanOrEqual(1);
  });
});
