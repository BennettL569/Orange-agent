import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

afterEach(() => localStorage.clear());

describe('update settings', () => {
  it('shows the installed version, checks on request only and points to orange self update', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Updates' });
    const status = await within(section).findByTestId('update-status');
    expect(status.textContent).toContain('0.1.0');
    expect(status.textContent).toContain('Never');
    // nothing was checked on its own: GET /updates reads the cache, it never contacts the release list
    expect(requestsTo(backend, 'POST', /^\/updates\/check$/)).toHaveLength(0);
    expect(screen.queryByTestId('update-banner')).toBeNull();
    expect((within(section).getByLabelText(/Check for new versions automatically/) as HTMLInputElement).checked).toBe(false);

    await user.click(within(section).getByRole('button', { name: 'Check now' }));
    expect(await within(section).findByText('Orange 0.2.0 is available.')).toBeTruthy();
    expect(requestsTo(backend, 'POST', /^\/updates\/check$/)).toHaveLength(1);
    expect(within(section).getAllByText('orange self update').length).toBeGreaterThan(0);
    const notes = within(section).getByRole('link', { name: 'Release notes' });
    expect(notes.getAttribute('href')).toBe('https://github.com/example/orange/releases/tag/v0.2.0');
    expect(notes.getAttribute('rel')).toBe('noopener noreferrer');

    // the banner appears with the same news; hiding it keeps it hidden for this version
    const banner = await screen.findByRole('region', { name: 'Orange update' });
    expect(banner.textContent).toContain('Orange 0.2.0 is available (installed: 0.1.0).');
    await user.click(within(banner).getByRole('button', { name: 'Hide the notice about Orange 0.2.0' }));
    await waitFor(() => expect(screen.queryByTestId('update-banner')).toBeNull());
    expect(localStorage.getItem('orange.update_banner_dismissed')).toBe('0.2.0');
  });

  it('saves the channel, automatic checks and reminders in the app config', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Updates' });
    await within(section).findByTestId('update-status');
    await user.selectOptions(within(section).getByLabelText('Release channel'), 'beta');
    await user.click(within(section).getByLabelText(/Check for new versions automatically/));
    await user.click(within(section).getByLabelText(/Remind me of new versions/));
    await user.click(within(within(section).getByTestId('update-settings')).getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Update settings saved.')).toBeTruthy();
    const [patch] = requestsTo(backend, 'PATCH', /^\/config$/);
    expect(patch?.body).toEqual({ updates: { channel: 'beta', auto_check: true, remind: false } });
    expect(backend.state.appConfig.updates).toMatchObject({ channel: 'beta', auto_check: true, remind: false });

    await user.click(within(section).getByRole('button', { name: 'Check now' }));
    expect(await within(section).findByText('0.3.0b1')).toBeTruthy();
    // reminders are off: no banner
    expect(screen.queryByTestId('update-banner')).toBeNull();
  });

  it('explains a missing release (nothing published yet, or a private repository)', async () => {
    const backend = createMockBackend();
    backend.state.updates.feed = [];
    const { user } = renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Updates' });
    await user.click(await within(section).findByRole('button', { name: 'Check now' }));
    const alert = await within(section).findByText(/No release list was found/);
    expect(alert.textContent).toContain('sh packaging/install.sh --source . --force');
    expect(alert.textContent).toContain('updates.feed_url');
  });

  it('cannot check in demo mode', async () => {
    const backend = createMockBackend();
    backend.state.updates.canCheck = false;
    renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Updates' });
    expect(((await within(section).findByRole('button', { name: 'Check now' })) as HTMLButtonElement).disabled).toBe(true);
    expect(within(section).getByText('Demo mode never touches the network, so it does not check for updates.')).toBeTruthy();
  });

  it('shows the banner from the cached check in Chinese', async () => {
    const backend = createMockBackend();
    backend.state.updates.checked = { channel: 'stable', at: '2026-12-01T08:00:00Z', latest: backend.state.updates.feed[1]! };
    renderApp('/', { backend, locale: 'zh-CN' });
    const banner = await screen.findByRole('region', { name: 'Orange 更新' });
    expect(banner.textContent).toContain('Orange 0.2.0 已发布（当前安装的是 0.1.0）。');
    expect(banner.textContent).toContain('orange self update');
  });

  it('keeps a dismissed version hidden, but shows a newer one', async () => {
    localStorage.setItem('orange.update_banner_dismissed', '0.2.0');
    const backend = createMockBackend();
    backend.state.updates.checked = { channel: 'stable', at: '2026-12-01T08:00:00Z', latest: backend.state.updates.feed[1]! };
    const first = renderApp('/', { backend });
    await screen.findAllByText(/Neural operators/);
    expect(screen.queryByTestId('update-banner')).toBeNull();
    first.unmount();
    backend.state.updates.checked = {
      channel: 'stable',
      at: '2026-12-02T08:00:00Z',
      latest: { ...backend.state.updates.feed[1]!, version: '0.2.1', tag: 'v0.2.1' },
    };
    renderApp('/', { backend });
    expect(await screen.findByTestId('update-banner')).toBeTruthy();
  });
});
