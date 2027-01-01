import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
// The page is a chunk of its own (routes.tsx): loaded here, with the other modules, and not within the
// one second a `findBy…` waits, which a busy machine needs for it alone.
import '../pages/ChatPage';
import { renderApp, wsPath } from '../test/renderApp';

const HINT = 'Read-only: this workspace was written by a newer version of Orange. Upgrade Orange to make changes.';

describe('read-only workspace: the banner', () => {
  it('says why (schema) and what to do, and keeps the header badge', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    renderApp(wsPath(''), { backend });
    const banner = await screen.findByTestId('read-only-banner');
    expect(banner.textContent).toContain('its orange.toml uses a newer format than this Orange understands');
    expect(banner.textContent).toContain('orange self update');
    expect(within(banner).getByRole('status')).toBeTruthy();
    expect(screen.getByText('Read-only')).toBeTruthy();
  });

  it('says why for a newer event log', async () => {
    const backend = createMockBackend({ readOnly: 'events' });
    renderApp(wsPath(''), { backend });
    const banner = await screen.findByTestId('read-only-banner');
    expect(banner.textContent).toContain('its event log uses a newer format than this Orange understands');
  });

  it('is absent for a writable workspace', async () => {
    renderApp(wsPath(''));
    await screen.findByText('Neural operators for structural mechanics');
    expect(screen.queryByTestId('read-only-banner')).toBeNull();
  });
});

describe('read-only workspace: write controls disabled, reads kept', () => {
  it('disables add point, verify and archive on the board, with the reason as tooltip', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    renderApp(wsPath('/points'), { backend });
    await screen.findByTestId('read-only-banner');
    const add = screen.getByRole('button', { name: '+ Add research point' }) as HTMLButtonElement;
    expect(add.disabled).toBe(true);
    expect(add.getAttribute('title')).toBe(HINT);
    const importIdeas = screen.getByRole('button', { name: 'Import ideas' }) as HTMLButtonElement;
    expect(importIdeas.disabled).toBe(true);
    const verify = (await screen.findByRole('button', { name: /Verify P0002/ })) as HTMLButtonElement;
    expect(verify.disabled).toBe(true);
    expect(verify.getAttribute('title')).toBe(HINT);
    const archive = screen.getByRole('button', { name: /Archive P0001/ }) as HTMLButtonElement;
    expect(archive.disabled).toBe(true);
    expect(archive.getAttribute('title')).toBe(HINT);
  });

  it('disables the reason and the block of an archived point', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    renderApp(wsPath('/points/P0008'), { backend });
    const note = await screen.findByTestId('archived-note');
    await screen.findByTestId('read-only-banner');
    for (const button of within(note).getAllByRole('button') as HTMLButtonElement[]) {
      expect(button.disabled).toBe(true);
      expect(button.getAttribute('title')).toBe(HINT);
    }
  });

  it('keeps filters, sorting and the view toggle enabled', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    const { user } = renderApp(wsPath('/points'), { backend });
    await screen.findByTestId('read-only-banner');
    await screen.findByTestId('card-P0001');
    expect((screen.getByLabelText('Search') as HTMLInputElement).disabled).toBe(false);
    expect((screen.getByLabelText('Status') as HTMLSelectElement).disabled).toBe(false);
    expect((screen.getByLabelText('Sort by') as HTMLSelectElement).disabled).toBe(false);
    const list = screen.getByRole('button', { name: 'List' }) as HTMLButtonElement;
    expect(list.disabled).toBe(false);
    await user.click(list);
    expect(await screen.findByTestId('row-P0001')).toBeTruthy();
  });

  it('disables starting an exploration', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    renderApp(wsPath('/explore'), { backend });
    await screen.findByTestId('read-only-banner');
    const start = screen.getByRole('button', { name: 'Start exploration' }) as HTMLButtonElement;
    expect(start.disabled).toBe(true);
    expect(start.getAttribute('title')).toBe(HINT);
  });

  it('disables the chat composer with the hint', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    renderApp(wsPath('/chat'), { backend });
    await screen.findByTestId('read-only-banner');
    const input = (await screen.findByLabelText('Message')) as HTMLTextAreaElement;
    expect(input.disabled).toBe(true);
    expect(input.getAttribute('title')).toBe(HINT);
    const send = screen.getByRole('button', { name: 'Send' }) as HTMLButtonElement;
    expect(send.disabled).toBe(true);
    expect(send.getAttribute('title')).toBe(HINT);
  });

  it('disables adding a reference even with a filled form', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    const { user } = renderApp(wsPath('/references'), { backend });
    await screen.findByTestId('read-only-banner');
    const section = screen.getByRole('region', { name: 'Add a work' });
    await user.type(within(section).getByLabelText(/DOI, arXiv id/), '10.1000/xyz');
    const submit = within(section).getByRole('button', { name: 'Verify and add' }) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    expect(submit.getAttribute('title')).toBe(HINT);
  });
});

describe('read-only workspace: reproduction packages', () => {
  it('disables exporting a package into the workspace', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    renderApp(wsPath('/results'), { backend });
    await screen.findByTestId('read-only-banner');
    const submit = (await screen.findByRole('button', { name: 'Export package' })) as HTMLButtonElement;
    expect(submit.disabled).toBe(true);
    expect(submit.getAttribute('title')).toBe(HINT);
  });
});

describe('read-only workspace: settings scopes', () => {
  it('disables a project-scope save but keeps the app-scope save enabled', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    const { user } = renderApp(wsPath('/settings'), { backend });
    const research = await screen.findByRole('region', { name: 'Verification and questions' });
    await user.click(await within(research).findByRole('radio', { name: /Manual/ }));
    const save = within(research).getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    expect(save.getAttribute('title')).toBe(HINT);

    const app = screen.getByRole('region', { name: 'App defaults' });
    const appSave = within(app).getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(appSave.disabled).toBe(false);
    expect(appSave.getAttribute('title')).toBeNull();
  });

  it('keeps the provider key form (app scope, keychain) usable', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    const { user } = renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Model providers' });
    const qwenRow = (await within(section).findByText('Qwen (DashScope)')).closest('tr')!;
    const setKey = within(qwenRow).getByRole('button', { name: 'Set the API key of Qwen (DashScope)' }) as HTMLButtonElement;
    expect(setKey.disabled).toBe(false);
    await user.click(setKey);
    const form = within(qwenRow).getByTestId('key-form-qwen');
    const input = within(form).getByLabelText('API key') as HTMLInputElement;
    expect(input.disabled).toBe(false);
    await user.type(input, 'sk-qwen-0123456789');
    const save = within(form).getByRole('button', { name: 'Save key' }) as HTMLButtonElement;
    expect(save.disabled).toBe(false);
    expect(save.getAttribute('title')).toBeNull();
  });
});