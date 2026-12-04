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

describe('target venues (PATCH …/config {venues: {targets}})', () => {
  it('changes a priority, adds a profile and removes a target', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Target venues' });
    await within(section).findByTestId('venue-targets');
    const rows = () => within(within(section).getByTestId('venue-targets')).getAllByRole('row').slice(1);
    expect(rows().map((r) => within(r).getByRole('rowheader').textContent)).toEqual([
      expect.stringMatching(/^CCF-B/),
      expect.stringMatching(/^CCF-A/),
      expect.stringMatching(/^CAS Q2/),
    ]);

    await user.selectOptions(within(section).getByRole('combobox', { name: 'Priority of CCF-A' }), 'primary');
    await waitFor(() => expect(requestsTo(backend, 'PATCH', /\/config$/)).toHaveLength(1));
    expect(requestsTo(backend, 'PATCH', /\/config$/)[0]?.body).toEqual({
      venues: {
        targets: [
          { id: 'ccf-b', priority: 'primary' },
          { id: 'ccf-a', priority: 'primary' },
          { id: 'cas-q2', priority: 'fallback' },
        ],
      },
    });

    // the picker offers only profiles that are not targets yet, grouped by kind
    const picker = within(section).getByRole('combobox', { name: 'Venue or tier class' });
    const offered = within(picker).getAllByRole('option').map((o) => (o as HTMLOptionElement).value).filter(Boolean);
    expect(offered.sort()).toEqual(['ccf-c', 'cmame', 'neurips']);
    await user.selectOptions(picker, 'neurips');
    await user.selectOptions(within(section).getByRole('combobox', { name: 'Priority' }), 'secondary');
    await user.click(within(section).getByRole('button', { name: 'Add target' }));
    expect(await screen.findByText('NeurIPS added as a target.')).toBeTruthy();
    expect(requestsTo(backend, 'PATCH', /\/config$/)[1]?.body).toEqual({
      venues: {
        targets: [
          { id: 'ccf-b', priority: 'primary' },
          { id: 'ccf-a', priority: 'primary' },
          { id: 'cas-q2', priority: 'fallback' },
          { id: 'neurips', priority: 'secondary' },
        ],
      },
    });
    await waitFor(() => expect(rows()).toHaveLength(4));

    await user.click(within(section).getByRole('button', { name: 'Remove CAS Q2 from the targets' }));
    expect(await screen.findByText('CAS Q2 removed from the targets.')).toBeTruthy();
    expect(backend.state.config.venues?.targets.map((x) => x.id)).toEqual(['ccf-b', 'ccf-a', 'neurips']);
    expect(requestsTo(backend, 'PATCH', /\/config$/).every((r) => r.headers.get('X-Orange-Client') === 'web')).toBe(true);
  });

  it('reorders targets', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Target venues' });
    await user.click(await within(section).findByRole('button', { name: 'Move CCF-A up' }));
    await waitFor(() => expect(backend.state.config.venues?.targets.map((x) => x.id)).toEqual(['ccf-a', 'ccf-b', 'cas-q2']));
  });
});

describe('app defaults (GET/PATCH /config)', () => {
  it('saves machine-wide defaults through the app config endpoint', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'App defaults' });
    const agent = (await within(section).findByRole('combobox', { name: 'Default agent language' })) as HTMLSelectElement;
    expect(agent.value).toBe('en');
    await user.selectOptions(agent, 'zh-CN');
    await user.click(within(section).getByRole('checkbox', { name: /Send crash reports/ }));
    await user.click(within(section).getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('App defaults saved.')).toBeTruthy();
    const [req] = requestsTo(backend, 'PATCH', /^\/config$/);
    expect(req?.headers.get('X-Orange-Client')).toBe('web');
    expect(req?.body).toEqual({
      locale: { ui_locale: 'en', agent_language: 'zh-CN', paper_language: 'en' },
      telemetry: { crash_reports: true },
      server: { port: 0 },
    });
    expect(backend.state.appConfig.locale.agent_language).toBe('zh-CN');
    // the project's own settings are untouched
    expect(requestsTo(backend, 'PATCH', /\/workspaces\/.*\/config$/)).toHaveLength(0);
  });
});

describe('language', () => {
  it('confirms a UI-language change in the new language and saves it for the workspace', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Language' });
    await user.selectOptions(within(section).getByRole('combobox', { name: 'Interface language' }), 'zh-CN');
    expect(await screen.findByText('设置已保存。')).toBeTruthy();
    expect(requestsTo(backend, 'PATCH', /\/workspaces\/.*\/config$/)[0]?.body).toEqual({ locale: { ui_locale: 'zh-CN' } });
  });
});

describe('model routing: embedding and reranking roles', () => {
  it('lists only the models of the kind a role takes', async () => {
    renderApp(wsPath('/settings'));
    const options = (select: HTMLElement) =>
      Array.from((select as HTMLSelectElement).options)
        .map((o) => o.value)
        .filter((v) => v && v !== '__other__'); // "Other model…" is not a model
    expect(options(await screen.findByLabelText('Model for Embedder'))).toEqual(['local:bge-m3']);
    expect(options(screen.getByLabelText('Model for Reranker'))).toEqual(['local:bge-reranker-v2-m3']);
    const chat = options(screen.getByLabelText('Model for Explorer'));
    expect(chat).toContain('local:qwen3-8b');
    expect(chat).not.toContain('local:bge-m3');
    expect(chat).not.toContain('local:bge-reranker-v2-m3');
    expect(screen.getByTestId('route-hint-embedder').textContent).toMatch(/only embedding models are listed/);
    expect(screen.queryByTestId('route-hint-explorer')).toBeNull();
  });

  it('takes a local model the catalog does not list through "Other model…"', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const select = await screen.findByLabelText('Model for Embedder');
    expect(within(select).getByRole('option', { name: 'Other model…' })).toBeTruthy();
    expect(within(screen.getByLabelText('Model for Explorer')).queryByRole('option', { name: 'Other model…' })).toBeNull();

    await user.selectOptions(select, 'Other model…');
    const input = screen.getByLabelText('Model name for Embedder (provider:model)');
    await user.type(input, 'bge-m3');
    await user.click(within(screen.getByTestId('route-embedder-other')).getByRole('button', { name: 'Use' }));
    expect((await screen.findByRole('alert')).textContent).toMatch(/provider:model/);
    expect(requestsTo(backend, 'PUT', /^\/models\/routing$/)).toHaveLength(0);

    await user.clear(input);
    await user.type(input, ' ollama:bge-m3 ');
    await user.click(within(screen.getByTestId('route-embedder-other')).getByRole('button', { name: 'Use' }));
    await waitFor(() => expect(requestsTo(backend, 'PUT', /^\/models\/routing$/)).toHaveLength(1));
    expect(requestsTo(backend, 'PUT', /^\/models\/routing$/)[0]?.body).toMatchObject({ scope: 'project', roles: { embedder: 'ollama:bge-m3' } });
    await waitFor(() => expect((screen.getByLabelText('Model for Embedder') as HTMLSelectElement).value).toBe('ollama:bge-m3'));
    expect(screen.queryByTestId('route-embedder-other')).toBeNull();
  });
});
