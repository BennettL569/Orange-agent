import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { OneTimeSecret } from '../lib/secret';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

const KEY = 'sk-qwen-0123456789';

/** Every mutation variable the cache still holds, serialised (private secret fields included as '[secret]'). */
function cachedVariables(queryClient: ReturnType<typeof renderApp>['queryClient']): string {
  return JSON.stringify(queryClient.getMutationCache().getAll().map((m) => m.state.variables));
}

describe('provider keys', () => {
  it('sets the key of an existing preset provider, clears the field and keeps no copy in the browser', async () => {
    const { user, backend, queryClient } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Model providers' });
    const qwenRow = (await within(section).findByText('Qwen (DashScope)')).closest('tr')!;
    expect(within(qwenRow).getByText('No API key')).toBeTruthy();

    await user.click(within(qwenRow).getByRole('button', { name: 'Set the API key of Qwen (DashScope)' }));
    const form = within(qwenRow).getByTestId('key-form-qwen');
    const input = within(form).getByLabelText('API key') as HTMLInputElement;
    expect(input.type).toBe('password');
    expect(input.getAttribute('aria-describedby')).toBeTruthy(); // the keychain hint is linked
    await user.type(input, KEY);
    await user.click(within(form).getByRole('button', { name: 'Save key' }));

    expect(await screen.findByText('Key for Qwen (DashScope) saved to the system keychain.')).toBeTruthy();
    const [req] = requestsTo(backend, 'PUT', /^\/providers\/qwen\/key$/);
    expect(req?.body).toEqual({ api_key: KEY });
    expect(req?.headers.get('X-Orange-Client')).toBe('web');
    await waitFor(() => expect(within(qwenRow).queryByTestId('key-form-qwen')).toBeNull());
    await waitFor(() => expect(within(qwenRow).getByRole('button', { name: 'Replace the API key of Qwen (DashScope)' })).toBeTruthy());
    expect(within(qwenRow).getByText('API key stored')).toBeTruthy();

    // Nothing in the mutation cache (or the DOM) holds the key any more.
    expect(cachedVariables(queryClient)).not.toContain(KEY);
    expect(document.body.innerHTML).not.toContain(KEY);
    expect(localStorage.length === 0 || !JSON.stringify({ ...localStorage }).includes(KEY)).toBe(true);
  });

  it('adds a provider without keeping the key in mutation state, and explains a duplicate id', async () => {
    const { user, backend, queryClient } = renderApp(wsPath('/settings'));
    await user.click(await screen.findByRole('button', { name: 'Add provider' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add a model provider' });
    await user.type(within(dialog).getByLabelText('ID'), 'deepseek');
    await user.type(within(dialog).getByLabelText('API key'), KEY);
    await user.click(within(dialog).getByRole('button', { name: 'Add provider' }));
    const alert = await within(dialog).findByRole('alert');
    expect(alert.textContent).toBe('A provider named “deepseek” already exists.');
    expect((within(dialog).getByLabelText('API key') as HTMLInputElement).value).toBe('');
    expect(requestsTo(backend, 'POST', /^\/providers$/)[0]?.body).toMatchObject({ id: 'deepseek', api_key: KEY });
    expect(cachedVariables(queryClient)).not.toContain(KEY);
  });

  it('OneTimeSecret hands out its value once and never serialises it', () => {
    const s = new OneTimeSecret('abc');
    expect(JSON.stringify({ s })).toBe('{"s":"[secret]"}');
    expect(String(s)).toBe('[secret]');
    expect(s.take()).toBe('abc');
    expect(s.take()).toBeUndefined();
    expect(new OneTimeSecret('').present).toBe(false);
  });
});
