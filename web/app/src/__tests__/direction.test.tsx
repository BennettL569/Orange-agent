import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('direction editor', () => {
  it('saves with the revision the edit was based on, so a concurrent change is refused (409)', async () => {
    const { user, backend } = renderApp(wsPath('/direction'));
    const editor = await screen.findByRole('textbox', { name: 'Direction' });
    await waitFor(() => expect(backend.sources.size).toBe(1));
    await user.type(editor, ' Also consider composites.'); // draft based on revision 3

    // Someone else (CLI / agent) saves revision 4; the SSE event refetches the direction.
    backend.state.direction = { ...backend.state.direction, text: 'Changed by the CLI.', revision: 4 };
    backend.emit('direction.set', null, {}, { kind: 'user', id: 'cli' });
    expect(await screen.findByTestId('direction-changed')).toBeTruthy();
    expect((editor as HTMLTextAreaElement).value).toMatch(/Also consider composites\.$/); // the draft is kept

    await user.click(screen.getByRole('button', { name: 'Save' }));
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(/changed elsewhere/);
    const [req] = requestsTo(backend, 'PUT', /\/direction$/);
    expect(req?.body).toMatchObject({ revision: 3 });
    expect(backend.state.direction.text).toBe('Changed by the CLI.'); // not overwritten

    await user.click(within(alert).getByRole('button', { name: 'Refresh' }));
    await waitFor(() => expect((screen.getByRole('textbox', { name: 'Direction' }) as HTMLTextAreaElement).value).toBe('Changed by the CLI.'));
  });

  it('saves normally when nothing changed in between', async () => {
    const { user, backend } = renderApp(wsPath('/direction'));
    const editor = await screen.findByRole('textbox', { name: 'Direction' });
    await user.type(editor, ' Extra.');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('Direction saved.')).toBeTruthy();
    expect(requestsTo(backend, 'PUT', /\/direction$/)[0]?.body).toMatchObject({ revision: 3 });
    expect(backend.state.direction.revision).toBe(4);
  });

  it('lets the user tick the sub-directions proposed by the scan', async () => {
    const { user, backend } = renderApp(wsPath('/direction'));
    const section = await screen.findByRole('region', { name: 'Sub-directions to explore' });
    const save = within(section).getByRole('button', { name: 'Save selection' });
    expect((save as HTMLButtonElement).disabled).toBe(true);
    await user.click(within(section).getByRole('checkbox', { name: /Digital twins of bridges/ }));
    await user.click(save);
    expect(await screen.findByText('2 sub-directions selected for exploration.')).toBeTruthy();
    expect(requestsTo(backend, 'POST', /\/direction\/subdirections$/)[0]?.body).toEqual({
      selected: ['fatigue-fracture', 'bridge-twins'],
      revision: 3,
    });
  });
});
