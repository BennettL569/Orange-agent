import { act, fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { createMockBackend } from '../mocks/backend';
import { LONG_LIST } from '../pages/settings/ModelSelect';
import {
  collectTakenProviderIds,
  deriveProviderId,
  idFromHost,
  slugifyProviderId,
} from '../pages/settings/providerUtils';
import { renderApp, requestsTo, wsPath, WS_ID } from '../test/renderApp';

const RELAY_KEY = 'sk-relay-secret-9876543210';

function cachedMutationVars(queryClient: ReturnType<typeof renderApp>['queryClient']): string {
  return JSON.stringify(queryClient.getMutationCache().getAll().map((m) => m.state.variables));
}

function cachedQueryData(queryClient: ReturnType<typeof renderApp>['queryClient']): string {
  return JSON.stringify(queryClient.getQueryCache().getAll().map((q) => q.state.data));
}

describe('provider id generation helpers', () => {
  it('slugifies ASCII names, falls back to host for Chinese names, and avoids presets and duplicates', () => {
    expect(slugifyProviderId('My Relay 01')).toBe('my-relay-01');
    expect(slugifyProviderId('我的中转站')).toBe('');
    expect(idFromHost('https://api.foo-bar.com/v1')).toBe('foo-bar');
    expect(idFromHost('https://api.relay.com.cn/v1')).toBe('relay');

    const taken = collectTakenProviderIds([]);
    // Never collides with a built-in preset or reserved `local`.
    expect(deriveProviderId('OpenAI', 'https://api.openai.com/v1', taken)).toBe('openai-2');
    expect(deriveProviderId('Local', '', taken)).toBe('local-2');
    expect(deriveProviderId('主力中转', 'https://api.foo-bar.com/v1', taken)).toBe('foo-bar');
    taken.add('foo-bar');
    expect(deriveProviderId('备用中转', 'https://api.foo-bar.com/v1', taken)).toBe('foo-bar-2');
  });
});

describe('third-party relays in Settings → Model providers', () => {
  afterEach(() => {
    localStorage.removeItem(LOCALE_STORAGE_KEY);
  });

  it('adds with name only (auto id), appends -2 for a duplicate name, runs auto connection test, and never keeps the key', async () => {
    const { user, backend, queryClient } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Model providers' });
    const topGroup = await within(section).findByTestId('custom-providers-group');
    expect(within(topGroup).getByText(/as many APIs as you need/)).toBeTruthy();

    // 1st relay: fill Name + API URL + API key + multiplier, do not open Advanced.
    await user.click(within(topGroup).getByRole('button', { name: 'Add relay' }));
    const dialog1 = await screen.findByRole('dialog', { name: 'Add a relay or custom endpoint' });
    expect(within(dialog1).getByText(/The relay can read everything you send/)).toBeTruthy();
    expect(within(dialog1).getByText(/vendor list price \$1, you pay ¥1 → about 0\.14/)).toBeTruthy();
    // Advanced starts closed.
    expect(within(dialog1).queryByLabelText('ID')).toBeNull();

    await user.type(within(dialog1).getByLabelText('Name'), 'My Relay');
    await user.type(within(dialog1).getByLabelText('API URL'), 'https://relay-a.example.com/v1');
    await user.type(within(dialog1).getByLabelText('API key'), RELAY_KEY);
    await user.type(within(dialog1).getByLabelText('Price multiplier (optional)'), '0.14');
    await user.click(within(dialog1).getByRole('button', { name: 'Add relay' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const postReqs = requestsTo(backend, 'POST', /^\/providers$/);
    expect(postReqs).toHaveLength(1);
    expect(postReqs[0]?.body).toEqual({
      id: 'my-relay',
      label: 'My Relay',
      kind: 'openai-compatible',
      base_url: 'https://relay-a.example.com/v1',
      price_multiplier: 0.14,
      api_key: RELAY_KEY,
    });

    // Auto connection test runs right after adding and shows result at the row.
    const card1 = await within(section).findByTestId('provider-my-relay');
    await waitFor(() => expect(requestsTo(backend, 'POST', /^\/providers\/my-relay\/test$/)).toHaveLength(1));
    expect(await within(card1).findByText(/Connected \(120 ms · 3 models\)/)).toBeTruthy();
    expect(within(card1).getByText('List price × 0.14')).toBeTruthy();
    expect(within(card1).getByText('3 known models')).toBeTruthy();

    // The key is nowhere in caches, DOM, or localStorage.
    expect(cachedMutationVars(queryClient)).not.toContain(RELAY_KEY);
    expect(cachedQueryData(queryClient)).not.toContain(RELAY_KEY);
    expect(document.body.innerHTML).not.toContain(RELAY_KEY);
    expect(JSON.stringify({ ...localStorage })).not.toContain(RELAY_KEY);

    // 2nd relay with the exact same name → auto id gets `-2`.
    await user.click(within(topGroup).getByRole('button', { name: 'Add relay' }));
    const dialog2 = await screen.findByRole('dialog', { name: 'Add a relay or custom endpoint' });
    await user.type(within(dialog2).getByLabelText('Name'), 'My Relay');
    await user.type(within(dialog2).getByLabelText('API URL'), 'https://relay-b.example.com/v1');
    await user.type(within(dialog2).getByLabelText('Price multiplier (optional)'), '0');
    await user.click(within(dialog2).getByRole('button', { name: 'Add relay' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(requestsTo(backend, 'POST', /^\/providers$/)[1]?.body).toMatchObject({
      id: 'my-relay-2',
      label: 'My Relay',
      base_url: 'https://relay-b.example.com/v1',
      price_multiplier: 0,
    });
    const card2 = await within(section).findByTestId('provider-my-relay-2');
    expect(within(card2).getByText('Free')).toBeTruthy();
  });

  it('derives the id from the host for a Chinese name and opens Advanced when the server refuses an id', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const { user, backend } = renderApp(wsPath('/settings'), { locale: 'zh-CN' });
    const section = await screen.findByRole('region', { name: '模型服务商' });

    await user.click(await within(section).findByRole('button', { name: '添加中转站' }));
    const dialog = await screen.findByRole('dialog', { name: '添加中转站' });
    await user.type(within(dialog).getByLabelText('名称'), '主力中转站');
    await user.type(within(dialog).getByLabelText('API 地址'), 'https://api.foo-bar.com/v1');
    await user.type(within(dialog).getByLabelText('API 密钥'), RELAY_KEY);

    // Simulate the server rejecting the id while Advanced is still closed.
    backend.failNext('POST', /^\/providers$/, 422, 'models.invalid_provider_id', 'invalid id', { provider: 'foo-bar' });
    await user.click(within(dialog).getByRole('button', { name: '添加' }));
    const idAlert = await within(dialog).findByRole('alert');
    expect(idAlert.textContent).toContain('foo-bar');
    // Advanced opened automatically and shows the generated host id in the ID field.
    const idInput = within(dialog).getByLabelText('ID') as HTMLInputElement;
    expect(idInput.value).toBe('foo-bar');
    expect(idInput.getAttribute('aria-invalid')).toBe('true');

    // Submit again (now succeeds with host-derived `foo-bar`).
    await user.click(within(dialog).getByRole('button', { name: '添加' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(requestsTo(backend, 'POST', /^\/providers$/).at(-1)?.body).toMatchObject({
      id: 'foo-bar',
      label: '主力中转站',
    });
    const card = await within(section).findByTestId('provider-foo-bar');
    expect(within(card).getByText('主力中转站')).toBeTruthy();
    expect(within(card).getByText('官方价')).toBeTruthy();
  });

  it('offers the suggestion button on base_url_needs_version, patches the URL and tests again', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'Alpha Relay',
      kind: 'openai-compatible',
      base_url: 'https://relay.example.com/alpha',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: null,
      model_prices: {},
      locality: 'remote',
      local: false,
    });
    backend.state.providerTestResults.alpha = {
      provider: 'alpha',
      ok: false,
      status: 200,
      code: 'connection.base_url_needs_version',
      message: 'The API address needs a version. Use https://relay.example.com/alpha/v1.',
      suggested_base_url: 'https://relay.example.com/alpha/v1',
      latency_ms: 12,
    };

    const { user } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-alpha');
    await user.click(within(card).getByRole('button', { name: 'Test connection to Alpha Relay' }));

    const alert = await within(card).findByRole('alert');
    expect(alert.textContent).toContain('https://relay.example.com/alpha/v1');
    const fixBtn = within(card).getByRole('button', { name: 'Use https://relay.example.com/alpha/v1' });
    await user.click(fixBtn);

    await waitFor(() => expect(requestsTo(backend, 'PATCH', /^\/providers\/alpha$/)).toHaveLength(1));
    expect(requestsTo(backend, 'PATCH', /^\/providers\/alpha$/)[0]?.body).toEqual({
      base_url: 'https://relay.example.com/alpha/v1',
    });
    await waitFor(() => expect(requestsTo(backend, 'POST', /^\/providers\/alpha\/test$/)).toHaveLength(2));
    expect(await within(card).findByText(/Connected \(120 ms · 3 models\)/)).toBeTruthy();
    expect(within(card).getByText('https://relay.example.com/alpha/v1')).toBeTruthy();
  });

  it('edits only changed fields and warns when changing host with a stored key', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'Alpha Relay',
      kind: 'openai-compatible',
      base_url: 'https://old-host.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: 'intl',
      preset: null,
      custom: true,
      price_multiplier: 0.2,
      model_prices: { 'foo-1': { input: 1, output: 2, currency: 'USD' } },
      locality: 'remote',
      local: false,
    });

    const { user } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-alpha');
    await user.click(within(card).getByRole('button', { name: 'Edit Alpha Relay' }));
    const dialog = await screen.findByRole('dialog', { name: 'Edit Alpha Relay' });

    // Edit dialog has no ID or API key field, and Save starts disabled when unchanged.
    expect(within(dialog).queryByLabelText('API key')).toBeNull();
    expect(within(dialog).queryByLabelText('ID')).toBeNull();
    const saveBtn = within(dialog).getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(saveBtn.disabled).toBe(true);

    // Change only the host in API URL → host-change key warning appears.
    const urlInput = within(dialog).getByLabelText('API URL');
    await user.clear(urlInput);
    await user.type(urlInput, 'https://new-host.example.org/v1');
    const warn = await within(dialog).findByTestId('host-change-warning');
    expect(warn.textContent).toContain('new-host.example.org');
    expect(warn.textContent).toContain('stored API key will be sent');
    expect(saveBtn.disabled).toBe(false);

    await user.click(saveBtn);
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    // PATCH carries ONLY `base_url` — not label, kind, region, price_multiplier or model_prices.
    const [patchReq] = requestsTo(backend, 'PATCH', /^\/providers\/alpha$/);
    expect(patchReq?.body).toEqual({ base_url: 'https://new-host.example.org/v1' });
    // Existing model_prices were preserved.
    expect(backend.state.providers.find((p) => p.id === 'alpha')?.model_prices).toEqual({
      'foo-1': { input: 1, output: 2, currency: 'USD' },
    });
  });

  it('deletes after showing app and project role usage and key deletion notice', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'Alpha Relay',
      kind: 'openai-compatible',
      base_url: 'https://alpha.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: 0.5,
      model_prices: {},
      locality: 'remote',
      local: false,
    });
    const explorer = backend.state.routing.roles.find((r) => r.role === 'explorer')!;
    explorer.project = 'alpha:claude-sonnet-4-5';
    explorer.model = 'alpha:claude-sonnet-4-5';
    const reviewer = backend.state.routing.roles.find((r) => r.role === 'reviewer')!;
    reviewer.app = 'alpha:gpt-4o-mini';
    reviewer.model = 'alpha:gpt-4o-mini';

    const { user } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-alpha');
    await user.click(within(card).getByRole('button', { name: 'Delete Alpha Relay' }));

    const dialog = await screen.findByRole('dialog', { name: 'Delete Alpha Relay?' });
    expect(within(dialog).getByText(/stored API key for Alpha Relay will also be deleted/)).toBeTruthy();
    const usageBox = await within(dialog).findByTestId('delete-provider-usage');
    expect(usageBox.textContent).toContain('Used in this project by: Explorer');
    expect(usageBox.textContent).toContain('Used in app defaults by: Reviewer');

    const usageReqs = requestsTo(backend, 'GET', /^\/providers\/alpha\/usage$/);
    expect(usageReqs[0]?.query.get('workspace')).toBe(WS_ID);

    await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(requestsTo(backend, 'DELETE', /^\/providers\/alpha$/)).toHaveLength(1);
    await waitFor(() => expect(screen.queryByTestId('provider-alpha')).toBeNull());
  });

  it('sets and clears model prices keeping other entries, adds an unlisted model price, and runs paid model test', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'Alpha Relay',
      kind: 'openai-compatible',
      base_url: 'https://alpha.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: 0.5,
      model_prices: { 'keep-me': { input: 2, output: 4, currency: 'USD' } },
      locality: 'remote',
      local: false,
    });
    backend.state.providerModels.alpha = {
      base_url: 'https://alpha.example.com/v1',
      fetched_at: '2026-12-27T18:00:00Z',
      ids: ['claude-sonnet-4-5', 'custom-foo-1'],
    };

    const { user } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-alpha');
    await user.click(within(card).getByRole('button', { name: 'Models and prices for Alpha Relay' }));
    const panel = await within(card).findByTestId('provider-models-alpha');

    // Paid mini-request disclaimer shown before clicking Test model.
    expect(within(panel).getByTestId('test-cost-note-alpha').textContent).toMatch(/may cost a very small amount/);

    // Reference-priced model shows scaled rate & source.
    const claudeRow = within(panel).getByTestId('provider-model-claude-sonnet-4-5');
    expect(within(claudeRow).getByText('List price × 0.5')).toBeTruthy();

    // Unknown-price model shows clear warning and Set price button.
    const unknownRow = within(panel).getByTestId('provider-model-custom-foo-1');
    expect(within(unknownRow).getByText(/Price unknown — calls to this model are blocked/)).toBeTruthy();
    await user.click(within(unknownRow).getByRole('button', { name: 'Set price' }));

    const priceDialog = await screen.findByRole('dialog', { name: 'Price for custom-foo-1' });
    await user.selectOptions(within(priceDialog).getByLabelText('Currency'), 'CNY');
    await user.type(within(priceDialog).getByLabelText('Input price (per 1M tokens)'), '7.2');
    await user.type(within(priceDialog).getByLabelText('Output price (per 1M tokens)'), '14.4');
    await user.click(within(priceDialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    // Sent whole map keeping `keep-me`.
    expect(requestsTo(backend, 'PATCH', /^\/providers\/alpha$/)[0]?.body).toEqual({
      model_prices: {
        'keep-me': { input: 2, output: 4, currency: 'USD' },
        'custom-foo-1': { input: 7.2, output: 14.4, currency: 'CNY' },
      },
    });
    await waitFor(() => expect(within(within(panel).getByTestId('provider-model-custom-foo-1')).getByText('Your price')).toBeTruthy());

    // Clear `custom-foo-1` price while keeping `keep-me`.
    await user.click(within(within(panel).getByTestId('provider-model-custom-foo-1')).getByRole('button', { name: 'Edit price' }));
    const editPriceDialog = await screen.findByRole('dialog', { name: 'Price for custom-foo-1' });
    await user.click(within(editPriceDialog).getByRole('button', { name: 'Clear custom price' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(requestsTo(backend, 'PATCH', /^\/providers\/alpha$/)[1]?.body).toEqual({
      model_prices: { 'keep-me': { input: 2, output: 4, currency: 'USD' } },
    });

    // Add a price for an unlisted model id.
    await user.click(within(panel).getByRole('button', { name: 'Add model price' }));
    const addPriceDialog = await screen.findByRole('dialog', { name: 'Add price for a model' });
    await user.type(within(addPriceDialog).getByLabelText('Model ID'), 'brand-new-v4');
    await user.type(within(addPriceDialog).getByLabelText('Input price (per 1M tokens)'), '0');
    await user.type(within(addPriceDialog).getByLabelText('Output price (per 1M tokens)'), '0');
    await user.click(within(addPriceDialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(requestsTo(backend, 'PATCH', /^\/providers\/alpha$/)[2]?.body).toEqual({
      model_prices: {
        'keep-me': { input: 2, output: 4, currency: 'USD' },
        'brand-new-v4': { input: 0, output: 0, currency: 'USD' },
      },
    });
    expect(await within(panel).findByTestId('provider-model-brand-new-v4')).toBeTruthy();

    // Paid mini-request test on a chat model shows ok + latency + cost.
    await user.click(within(claudeRow).getByRole('button', { name: /Test model claude-sonnet-4-5/ }));
    expect(await within(claudeRow).findByText(/OK \(210 ms · \$0\.00225\)/)).toBeTruthy();
    expect(requestsTo(backend, 'POST', /^\/providers\/alpha\/test$/).at(-1)?.body).toEqual({ model: 'claude-sonnet-4-5' });
  });

  it('says why a service refused a model and when it does not report usage', async () => {
    const backend = createMockBackend();
    const relay = {
      id: 'alpha', label: 'Alpha', kind: 'openai-compatible' as const, base_url: 'https://alpha.example.com/v1',
      preset: null, custom: true, configured: true, enabled: true, key_present: true, locality: 'remote' as const,
      model_prices: { 'gpt-4o-mini': { input: 1, output: 2, currency: 'USD' as const }, 'claude-sonnet-4-5': { input: 3, output: 4, currency: 'USD' as const } },
    };
    backend.state.providers.push(relay as unknown as (typeof backend.state.providers)[number]);
    backend.state.providerModelTestResults['alpha:gpt-4o-mini'] = { ok: false, code: 'connection.model_refused', status: 503, latency_ms: 5 };
    backend.state.providerModelTestResults['alpha:claude-sonnet-4-5'] = { ok: true, latency_ms: 5, cost_usd: 0.001, usage_estimated: true };
    const { user } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-alpha');
    await user.click(within(card).getByTestId('models-toggle-alpha'));
    await user.click(await within(card).findByRole('button', { name: /Test model gpt-4o-mini/ }));
    expect((await within(card).findByRole('alert')).textContent).toMatch(/HTTP 503/);
    await user.click(within(card).getByRole('button', { name: /Test model claude-sonnet-4-5/ }));
    expect(await within(card).findByText(/does not report token usage/)).toBeTruthy();
  });

  it('shows relay models grouped by provider label in Model routing and links unknown-price warnings to provider prices', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'My Main Relay',
      kind: 'openai-compatible',
      base_url: 'https://alpha.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: 0.2,
      model_prices: {},
      locality: 'remote',
      local: false,
    });
    backend.state.providerModels.alpha = {
      base_url: 'https://alpha.example.com/v1',
      fetched_at: '2026-12-27T18:00:00Z',
      ids: ['claude-sonnet-4-5', 'custom-foo-1'],
    };

    const { user } = renderApp(wsPath('/settings'), { backend });
    const explorerSelect = await screen.findByLabelText('Model for Explorer');
    const relayGroup = within(explorerSelect).getByRole('group', { name: 'My Main Relay' });
    expect(within(relayGroup).getByRole('option', { name: 'alpha:claude-sonnet-4-5' })).toBeTruthy();
    expect(within(relayGroup).getByRole('option', { name: 'alpha:custom-foo-1' })).toBeTruthy();
    // "Other model…" stays available.
    expect(within(explorerSelect).getByRole('option', { name: 'Other model…' })).toBeTruthy();

    // Pick the unpriced model → routing warning appears with link to My Main Relay's prices.
    await user.selectOptions(explorerSelect, 'alpha:custom-foo-1');
    const warnings = await screen.findByTestId('route-warnings-explorer');
    expect(warnings.textContent).toContain('No price for alpha:custom-foo-1');
    const link = within(warnings).getByRole('link', { name: 'Set price in My Main Relay' });
    expect(link.getAttribute('href')).toBe('#provider-alpha');

    // Clicking the link opens that provider's Models & prices panel.
    await user.click(link);
    expect(await screen.findByTestId('provider-models-alpha')).toBeTruthy();
  });

  it('keeps long model lists (5000 ids) usable with filtering and paging without rendering all rows at once', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'mega',
      label: 'Mega Relay',
      kind: 'openai-compatible',
      base_url: 'https://mega.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: 0,
      model_prices: {},
      locality: 'remote',
      local: false,
    });
    backend.state.providerModels.mega = {
      base_url: 'https://mega.example.com/v1',
      fetched_at: '2026-12-27T18:00:00Z',
      ids: Array.from({ length: 5000 }, (_, i) => `model-${String(i + 1).padStart(4, '0')}`),
    };

    const { user } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-mega');
    // the model pickers of the page (one per role) hold the 5000 ids only once they are used
    await screen.findByLabelText('Model for Explorer');
    expect(document.querySelectorAll('option').length).toBeLessThan(500);
    await user.click(within(card).getByRole('button', { name: 'Models and prices for Mega Relay' }));
    const panel = await within(card).findByTestId('provider-models-mega');
    const list = within(panel).getByTestId('provider-models-list-mega');
    expect(within(list).getAllByRole('listitem')).toHaveLength(50);

    const filter = within(panel).getByLabelText('Filter models of Mega Relay');
    await user.type(filter, 'model-4999');
    expect(within(within(panel).getByTestId('provider-models-list-mega')).getAllByRole('listitem')).toHaveLength(1);
    expect(within(panel).getByTestId('provider-model-model-4999')).toBeTruthy();
  });

  it('fills a model picker with a long list when it is reached by keyboard or pointer, and saves the choice', async () => {
    const backend = createMockBackend();
    const ids = Array.from({ length: LONG_LIST + 50 }, (_, i) => `model-${String(i + 1).padStart(4, '0')}`);
    backend.state.providers.push({
      id: 'mega',
      label: 'Mega Relay',
      kind: 'openai-compatible',
      base_url: 'https://mega.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: 0,
      model_prices: {},
      locality: 'remote',
      local: false,
    });
    backend.state.providerModels.mega = { base_url: 'https://mega.example.com/v1', fetched_at: '2026-12-27T18:00:00Z', ids };

    const { user } = renderApp(wsPath('/settings'), { backend });
    const explorer = await screen.findByLabelText<HTMLSelectElement>('Model for Explorer');
    const orchestrator = screen.getByLabelText<HTMLSelectElement>('Model for Orchestrator');
    const offered = (select: HTMLSelectElement) => within(select).queryAllByRole('option', { name: /^mega:/ }).length;
    // unused: what is chosen now, the default and "Other model…"
    expect([offered(explorer), offered(orchestrator)]).toEqual([0, 0]);
    expect(within(explorer).getByRole('option', { name: 'Other model…' })).toBeTruthy();
    const shown = explorer.selectedOptions[0]!.textContent;

    act(() => explorer.focus()); // Tab, a screen reader, a phone
    expect(offered(explorer)).toBe(ids.length);
    expect(explorer.selectedOptions[0]!.textContent).toBe(shown);
    fireEvent.pointerDown(orchestrator); // before the browser opens the list
    expect(offered(orchestrator)).toBe(ids.length);

    await user.selectOptions(explorer, 'mega:model-0250');
    await waitFor(() => expect(requestsTo(backend, 'PUT', /\/models\/routing$/)).toHaveLength(1));
    expect(JSON.stringify(requestsTo(backend, 'PUT', /\/models\/routing$/)[0]!.body)).toContain('mega:model-0250');
    await waitFor(() => expect(screen.getByLabelText<HTMLSelectElement>('Model for Explorer').value).toBe('mega:model-0250'));
  });

  it('refreshes model picker after fetching a provider model list and supports built-in provider unlisted model prices', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'relay1',
      label: 'Fast Relay',
      kind: 'openai-compatible',
      base_url: 'https://fast.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: 0.25,
      model_prices: {},
      locality: 'remote',
      local: false,
    });
    backend.state.providerModelCatalog.relay1 = ['claude-sonnet-4-5'];

    const { user } = renderApp(wsPath('/settings'), { backend });
    // Before fetching, relay1 has no cached models in the routing picker.
    const explorerSelect = await screen.findByLabelText('Model for Explorer');
    expect(within(explorerSelect).queryByRole('group', { name: 'Fast Relay' })).toBeNull();

    // Expand relay1's Models & prices and click Fetch model list.
    const card = await screen.findByTestId('provider-relay1');
    await user.click(within(card).getByRole('button', { name: 'Models and prices for Fast Relay' }));
    const panel = await within(card).findByTestId('provider-models-relay1');
    await user.click(within(panel).getByRole('button', { name: 'Fetch model list' }));
    expect(await within(panel).findByTestId('provider-model-claude-sonnet-4-5')).toBeTruthy();

    // Routing picker immediately reflects the newly fetched relay model grouped under its label.
    await waitFor(() => {
      const group = within(screen.getByLabelText('Model for Explorer')).getByRole('group', { name: 'Fast Relay' });
      expect(within(group).getByRole('option', { name: 'relay1:claude-sonnet-4-5' })).toBeTruthy();
    });

    // Built-in provider (DeepSeek) can also expand Models & prices and add a price for a new model.
    const dsRow = screen.getByTestId('provider-deepseek');
    await user.click(within(dsRow).getByRole('button', { name: 'Models and prices for DeepSeek' }));
    const dsPanel = await screen.findByTestId('provider-models-deepseek');
    await user.click(within(dsPanel).getByRole('button', { name: 'Add model price' }));
    const dlg = await screen.findByRole('dialog', { name: 'Add price for a model' });
    await user.type(within(dlg).getByLabelText('Model ID'), 'deepseek-v4');
    await user.type(within(dlg).getByLabelText('Input price (per 1M tokens)'), '2');
    await user.type(within(dlg).getByLabelText('Output price (per 1M tokens)'), '8');
    await user.click(within(dlg).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(requestsTo(backend, 'PATCH', /^\/providers\/deepseek$/)[0]?.body).toEqual({
      model_prices: { 'deepseek-v4': { input: 2, output: 8, currency: 'USD' } },
    });
    expect(await within(dsPanel).findByTestId('provider-model-deepseek-v4')).toBeTruthy();
  });

  it('prevents double submission on double click and invalidates privacy dataflow on provider mutations', async () => {
    const backend = createMockBackend({ latencyMs: 40 });
    const { user } = renderApp(wsPath('/settings'), { backend });
    await screen.findByTestId('dataflow');
    const initialDataflow = requestsTo(backend, 'GET', /^\/privacy\/dataflow$/).length;

    await user.click(await screen.findByTestId('add-relay-btn'));
    const dialog = await screen.findByRole('dialog', { name: 'Add a relay or custom endpoint' });
    await user.type(within(dialog).getByLabelText('Name'), 'Guard Relay');
    await user.type(within(dialog).getByLabelText('API URL'), 'https://guard.example.com/v1');
    const submitBtn = within(dialog).getByRole('button', { name: 'Add relay' });
    await user.dblClick(submitBtn);

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(requestsTo(backend, 'POST', /^\/providers$/)).toHaveLength(1);
    // Privacy data flow was invalidated after adding a provider.
    await waitFor(() =>
      expect(requestsTo(backend, 'GET', /^\/privacy\/dataflow$/).length).toBeGreaterThan(initialDataflow),
    );
  });

  it('sets, displays with currency, validates, preserves and clears cached input price', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'Alpha Relay',
      kind: 'openai-compatible',
      base_url: 'https://alpha.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: 0.5,
      model_prices: {
        'pre-cached': { input: 7.2, output: 14.4, cache_read: 1.8, cache_write: 9, currency: 'CNY' },
      },
      locality: 'remote',
      local: false,
    });
    backend.state.providerModels.alpha = {
      base_url: 'https://alpha.example.com/v1',
      fetched_at: '2026-12-27T18:00:00Z',
      ids: ['custom-foo-1', 'pre-cached'],
    };

    const { user } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-alpha');
    await user.click(within(card).getByRole('button', { name: 'Models and prices for Alpha Relay' }));
    const panel = await within(card).findByTestId('provider-models-alpha');
    const row = within(panel).getByTestId('provider-model-custom-foo-1');

    // Stored cached input on pre-cached is displayed with its CNY currency.
    const preRow = within(panel).getByTestId('provider-model-pre-cached');
    expect(preRow.textContent).toContain('¥7.20');
    expect(preRow.textContent).toContain('¥14.40');
    expect(preRow.textContent).toContain('¥1.80');

    await user.click(within(row).getByRole('button', { name: 'Set price' }));
    const dialog = await screen.findByRole('dialog', { name: 'Price for custom-foo-1' });
    // Help text explains leaving it empty counts cached input at full input price.
    expect(within(dialog).getByText(/full input price/i)).toBeTruthy();

    await user.selectOptions(within(dialog).getByLabelText('Currency'), 'CNY');
    await user.type(within(dialog).getByLabelText('Input price (per 1M tokens)'), '7.2');
    await user.type(within(dialog).getByLabelText('Output price (per 1M tokens)'), '14.4');
    const cacheField = within(dialog).getByLabelText(/Cached input/i);

    // Above input price -> rejected client-side.
    await user.type(cacheField, '8');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByRole('alert')).toBeTruthy();
    expect(requestsTo(backend, 'PATCH', /^\/providers\/alpha$/)).toHaveLength(0);

    // Negative -> rejected client-side.
    await user.clear(cacheField);
    await user.type(cacheField, '-1');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByRole('alert')).toBeTruthy();
    expect(requestsTo(backend, 'PATCH', /^\/providers\/alpha$/)).toHaveLength(0);

    // Valid cached input price in CNY -> saved and displayed with ¥ currency.
    await user.clear(cacheField);
    await user.type(cacheField, '1.8');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    expect(requestsTo(backend, 'PATCH', /^\/providers\/alpha$/)[0]?.body).toEqual({
      model_prices: {
        'pre-cached': { input: 7.2, output: 14.4, cache_read: 1.8, cache_write: 9, currency: 'CNY' },
        'custom-foo-1': { input: 7.2, output: 14.4, cache_read: 1.8, currency: 'CNY' },
      },
    });
    await waitFor(() => {
      const updated = within(panel).getByTestId('provider-model-custom-foo-1');
      expect(updated.textContent).toContain('¥7.20');
      expect(updated.textContent).toContain('¥14.40');
      expect(updated.textContent).toContain('¥1.80');
    });

    // Editing only input on pre-cached preserves both stored cache_read (pre-filled) and cache_write.
    await user.click(within(within(panel).getByTestId('provider-model-pre-cached')).getByRole('button', { name: 'Edit price' }));
    const editDialog = await screen.findByRole('dialog', { name: 'Price for pre-cached' });
    const editCache = within(editDialog).getByLabelText(/Cached input/i) as HTMLInputElement;
    expect(editCache.value).toBe('1.8');
    const editInput = within(editDialog).getByLabelText('Input price (per 1M tokens)');
    await user.clear(editInput);
    await user.type(editInput, '8');
    await user.click(within(editDialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    expect(requestsTo(backend, 'PATCH', /^\/providers\/alpha$/)[1]?.body).toEqual({
      model_prices: {
        'pre-cached': { input: 8, output: 14.4, cache_read: 1.8, cache_write: 9, currency: 'CNY' },
        'custom-foo-1': { input: 7.2, output: 14.4, cache_read: 1.8, currency: 'CNY' },
      },
    });

    // Clearing the Cached input box sends cache_read: null while keeping cache_write.
    await user.click(within(within(panel).getByTestId('provider-model-pre-cached')).getByRole('button', { name: 'Edit price' }));
    const clearCacheDialog = await screen.findByRole('dialog', { name: 'Price for pre-cached' });
    await user.clear(within(clearCacheDialog).getByLabelText(/Cached input/i));
    await user.click(within(clearCacheDialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(requestsTo(backend, 'PATCH', /^\/providers\/alpha$/)[2]?.body).toEqual({
      model_prices: {
        'pre-cached': { input: 8, output: 14.4, cache_read: null, cache_write: 9, currency: 'CNY' },
        'custom-foo-1': { input: 7.2, output: 14.4, cache_read: 1.8, currency: 'CNY' },
      },
    });

    // A new currency does not carry the cache-write price (no field for it) over in the old one.
    await user.click(within(within(panel).getByTestId('provider-model-pre-cached')).getByRole('button', { name: 'Edit price' }));
    const currencyDialog = await screen.findByRole('dialog', { name: 'Price for pre-cached' });
    await user.selectOptions(within(currencyDialog).getByLabelText('Currency'), 'USD');
    await user.click(within(currencyDialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(requestsTo(backend, 'PATCH', /^\/providers\/alpha$/)[3]?.body).toMatchObject({
      model_prices: { 'pre-cached': { cache_write: null, currency: 'USD' } },
    });

    // Clear custom price removes everything for pre-cached.
    await user.click(within(within(panel).getByTestId('provider-model-pre-cached')).getByRole('button', { name: 'Edit price' }));
    const clearAllDialog = await screen.findByRole('dialog', { name: 'Price for pre-cached' });
    await user.click(within(clearAllDialog).getByRole('button', { name: 'Clear custom price' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(requestsTo(backend, 'PATCH', /^\/providers\/alpha$/)[4]?.body).toEqual({
      model_prices: {
        'custom-foo-1': { input: 7.2, output: 14.4, cache_read: 1.8, currency: 'CNY' },
      },
    });
  });

  it('shows the updated model price immediately even when GET /providers is held back', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'Alpha Relay',
      kind: 'openai-compatible',
      base_url: 'https://alpha.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: null,
      model_prices: { 'custom-foo-1': { input: 1, output: 2, currency: 'USD' } },
      locality: 'remote',
      local: false,
    });
    backend.state.providerModels.alpha = {
      base_url: 'https://alpha.example.com/v1',
      fetched_at: '2026-12-27T18:00:00Z',
      ids: ['custom-foo-1'],
    };

    let holdProviders = false;
    const origFetch = backend.fetch;
    backend.fetch = (input, init) => {
      const method = (init.method ?? 'GET').toUpperCase();
      if (holdProviders && method === 'GET' && /\/api\/providers(?:\?|$)/.test(input)) {
        return new Promise<Response>(() => {});
      }
      return origFetch(input, init);
    };

    const { user } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-alpha');
    await user.click(within(card).getByRole('button', { name: 'Models and prices for Alpha Relay' }));
    const panel = await within(card).findByTestId('provider-models-alpha');
    expect(within(panel).getByTestId('provider-model-custom-foo-1').textContent).toContain('$1.00');

    // Hold back GET /providers from now on (simulating slow keychain reads).
    holdProviders = true;

    await user.click(within(within(panel).getByTestId('provider-model-custom-foo-1')).getByRole('button', { name: 'Edit price' }));
    const dialog = await screen.findByRole('dialog', { name: 'Price for custom-foo-1' });
    await user.selectOptions(within(dialog).getByLabelText('Currency'), 'CNY');
    const inputBox = within(dialog).getByLabelText('Input price (per 1M tokens)');
    const outputBox = within(dialog).getByLabelText('Output price (per 1M tokens)');
    await user.clear(inputBox);
    await user.type(inputBox, '9.5');
    await user.clear(outputBox);
    await user.type(outputBox, '19');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    await waitFor(() => {
      const row = within(panel).getByTestId('provider-model-custom-foo-1');
      expect(row.textContent).toContain('¥9.50');
      expect(row.textContent).toContain('¥19.00');
      expect(row.textContent).toContain('Your price');
    });
  });

  it('prefers fresh GET /providers/{id}/models model_prices over a stale providers cache and preserves CLI prices on save', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'Alpha Relay',
      kind: 'openai-compatible',
      base_url: 'https://alpha.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: null,
      model_prices: { 'custom-foo-1': { input: 1, output: 2, currency: 'USD' } },
      locality: 'remote',
      local: false,
    });
    backend.state.providerModels.alpha = {
      base_url: 'https://alpha.example.com/v1',
      fetched_at: '2026-12-27T18:00:00Z',
      ids: ['custom-foo-1', 'custom-bar-2'],
    };

    // Intercept GET /providers to return stale prices while GET /providers/alpha/models returns fresh ones
    // (as after `orange provider price` with a slow/cached GET /providers).
    const origFetch = backend.fetch;
    let firstProvidersReturned = false;
    backend.fetch = async (input, init) => {
      const method = (init.method ?? 'GET').toUpperCase();
      if (method === 'GET' && /\/api\/providers(?:\?|$)/.test(input)) {
        if (firstProvidersReturned) return new Promise<Response>(() => {});
        const res = await origFetch(input, init);
        firstProvidersReturned = true;
        // Simulate CLI updating prices right after the stale GET /providers snapshot was produced.
        const alpha = backend.state.providers.find((x) => x.id === 'alpha')!;
        alpha.model_prices = {
          'custom-foo-1': { input: 5, output: 10, currency: 'CNY' },
          'cli-only-model': { input: 3, output: 6, currency: 'USD' },
        };
        return res;
      }
      return origFetch(input, init);
    };

    const { user } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-alpha');
    await user.click(within(card).getByRole('button', { name: 'Models and prices for Alpha Relay' }));
    const panel = await within(card).findByTestId('provider-models-alpha');

    // Fresh prices from GET /providers/alpha/models win over the stale provider cache.
    await waitFor(() => {
      const fooRow = within(panel).getByTestId('provider-model-custom-foo-1');
      expect(fooRow.textContent).toContain('¥5.00');
      expect(fooRow.textContent).toContain('¥10.00');
      expect(fooRow.textContent).toContain('Your price');
      const cliRow = within(panel).getByTestId('provider-model-cli-only-model');
      expect(cliRow.textContent).toContain('$3.00');
    });

    // Saving a price for custom-bar-2 merges onto the fresh map and keeps cli-only-model + updated custom-foo-1.
    await user.click(within(within(panel).getByTestId('provider-model-custom-bar-2')).getByRole('button', { name: 'Set price' }));
    const dialog = await screen.findByRole('dialog', { name: 'Price for custom-bar-2' });
    await user.type(within(dialog).getByLabelText('Input price (per 1M tokens)'), '4');
    await user.type(within(dialog).getByLabelText('Output price (per 1M tokens)'), '8');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    expect(requestsTo(backend, 'PATCH', /^\/providers\/alpha$/)[0]?.body).toEqual({
      model_prices: {
        'custom-foo-1': { input: 5, output: 10, currency: 'CNY' },
        'cli-only-model': { input: 3, output: 6, currency: 'USD' },
        'custom-bar-2': { input: 4, output: 8, currency: 'USD' },
      },
    });
  });

  it('shows "Updating price…" instead of the old amount or "Your price" while follow-up GET /models is held back after clearing', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'Alpha Relay',
      kind: 'openai-compatible',
      base_url: 'https://alpha.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: null,
      model_prices: { 'pre-cached': { input: 12.5, output: 25, currency: 'USD' } },
      locality: 'remote',
      local: false,
    });
    backend.state.providerModels.alpha = {
      base_url: 'https://alpha.example.com/v1',
      fetched_at: '2026-12-27T18:00:00Z',
      ids: ['pre-cached'],
    };

    let holdModels = false;
    const pendingReleases: (() => void)[] = [];
    const origFetch = backend.fetch;
    backend.fetch = (input, init) => {
      const method = (init.method ?? 'GET').toUpperCase();
      if (holdModels && method === 'GET' && /\/api\/providers\/alpha\/models/.test(input)) {
        return new Promise<Response>((resolve) => {
          pendingReleases.push(() => {
            void origFetch(input, init).then(resolve);
          });
        });
      }
      return origFetch(input, init);
    };

    const { user } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-alpha');
    await user.click(within(card).getByRole('button', { name: 'Models and prices for Alpha Relay' }));
    const panel = await within(card).findByTestId('provider-models-alpha');
    expect(within(panel).getByTestId('provider-model-pre-cached').textContent).toContain('$12.50');
    expect(within(panel).getByTestId('provider-model-pre-cached').textContent).toContain('Your price');

    // Hold back follow-up GET /providers/alpha/models after clearing custom price
    holdModels = true;
    await user.click(within(within(panel).getByTestId('provider-model-pre-cached')).getByRole('button', { name: 'Edit price' }));
    const dialog = await screen.findByRole('dialog', { name: 'Price for pre-cached' });
    await user.click(within(dialog).getByRole('button', { name: 'Clear custom price' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    await waitFor(() => {
      const row = within(panel).getByTestId('provider-model-pre-cached');
      expect(row.textContent).toContain('Updating price…');
      expect(row.textContent).not.toContain('$12.50');
      expect(row.textContent).not.toContain('Your price');
      expect(row.textContent).not.toContain('Price unknown');
    });

    // Release the held GET -> real unknown/catalog price replaces the updating text
    holdModels = false;
    for (const release of pendingReleases.splice(0)) release();
    await waitFor(() => {
      const row = within(panel).getByTestId('provider-model-pre-cached');
      expect(row.textContent).not.toContain('Updating price…');
      expect(row.textContent).toContain('Price unknown');
    });
  });

  it('refetches providers and models on in-app navigation and window focus within staleTime', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'Alpha Relay',
      kind: 'openai-compatible',
      base_url: 'https://alpha.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: null,
      model_prices: { 'custom-foo-1': { input: 1, output: 2, currency: 'USD' } },
      locality: 'remote',
      local: false,
    });
    backend.state.providerModels.alpha = {
      base_url: 'https://alpha.example.com/v1',
      fetched_at: '2026-12-27T18:00:00Z',
      ids: ['custom-foo-1'],
    };

    const { user, router } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-alpha');
    await user.click(within(card).getByRole('button', { name: 'Models and prices for Alpha Relay' }));
    const panel = await within(card).findByTestId('provider-models-alpha');
    expect(within(panel).getByTestId('provider-model-custom-foo-1').textContent).toContain('$1.00');

    // Navigate away and edit price outside the app (e.g. CLI `orange provider price`)
    await router.navigate(wsPath('/papers'));
    await screen.findByRole('heading', { level: 1, name: 'Papers' });
    const alpha = backend.state.providers.find((p) => p.id === 'alpha')!;
    alpha.model_prices = { 'custom-foo-1': { input: 4.5, output: 9, currency: 'USD' } };

    // Return to Settings within < 15 s -> refetches immediately on mount
    await router.navigate(wsPath('/settings'));
    const card2 = await screen.findByTestId('provider-alpha');
    await user.click(within(card2).getByRole('button', { name: 'Models and prices for Alpha Relay' }));
    await waitFor(() => {
      const row = within(card2).getByTestId('provider-model-custom-foo-1');
      expect(row.textContent).toContain('$4.50');
    });

    // Change price again and trigger window focus (visibilitychange in TanStack Query v5) -> refetches
    alpha.model_prices = { 'custom-foo-1': { input: 7.25, output: 14.5, currency: 'USD' } };
    window.dispatchEvent(new Event('visibilitychange'));
    await waitFor(() => {
      const row = within(card2).getByTestId('provider-model-custom-foo-1');
      expect(row.textContent).toContain('$7.25');
    });
  });

  it('reloads provider list and models on a window focus event alone (G4)', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'Alpha Relay',
      kind: 'openai-compatible',
      base_url: 'https://alpha.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: null,
      model_prices: { 'custom-foo-1': { input: 1, output: 2, currency: 'USD' } },
      locality: 'remote',
      local: false,
    });
    backend.state.providerModels.alpha = {
      base_url: 'https://alpha.example.com/v1',
      fetched_at: '2026-12-27T18:00:00Z',
      ids: ['custom-foo-1'],
    };

    const { user } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-alpha');
    await user.click(within(card).getByRole('button', { name: 'Models and prices for Alpha Relay' }));
    expect(within(card).getByTestId('provider-model-custom-foo-1').textContent).toContain('$1.00');

    const alpha = backend.state.providers.find((p) => p.id === 'alpha')!;
    alpha.label = 'Alpha Relay Updated';
    alpha.model_prices = { 'custom-foo-1': { input: 9.5, output: 19, currency: 'USD' } };

    window.dispatchEvent(new Event('focus'));
    await waitFor(() => {
      expect(screen.getByTestId('provider-alpha').textContent).toContain('Alpha Relay Updated');
      expect(screen.getByTestId('provider-model-custom-foo-1').textContent).toContain('$9.50');
    });
  });

  it('keeps provider rows, model list, and open price dialog when background refetch fails on visibilitychange and focus (G3)', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'Alpha Relay',
      kind: 'openai-compatible',
      base_url: 'https://alpha.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: null,
      model_prices: { 'custom-foo-1': { input: 1, output: 2, currency: 'USD' } },
      locality: 'remote',
      local: false,
    });
    backend.state.providerModels.alpha = {
      base_url: 'https://alpha.example.com/v1',
      fetched_at: '2026-12-27T18:00:00Z',
      ids: ['custom-foo-1'],
    };

    let failProviders = false;
    let failedHits = 0;
    const origFetch = backend.fetch;
    backend.fetch = async (input, init) => {
      const method = (init.method ?? 'GET').toUpperCase();
      if (failProviders && method === 'GET' && /\/api\/providers(?:\/alpha\/models)?(?:\?|$)/.test(input)) {
        failedHits += 1;
        return new Response(JSON.stringify({ error: { code: 'internal', message: 'server restarting' } }), {
          status: 500,
          headers: { 'Content-Type': 'application/json' },
        });
      }
      return origFetch(input, init);
    };

    const { user } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-alpha');
    await user.click(within(card).getByRole('button', { name: 'Models and prices for Alpha Relay' }));
    const panel = await within(card).findByTestId('provider-models-alpha');
    await user.click(within(within(panel).getByTestId('provider-model-custom-foo-1')).getByRole('button', { name: 'Edit price' }));
    const dialog = await screen.findByRole('dialog', { name: 'Price for custom-foo-1' });
    const inputField = within(dialog).getByLabelText('Input price (per 1M tokens)') as HTMLInputElement;
    await user.clear(inputField);
    await user.type(inputField, '12.34');
    expect(inputField.value).toBe('12.34');

    failProviders = true;
    window.dispatchEvent(new Event('visibilitychange'));
    window.dispatchEvent(new Event('focus'));
    await waitFor(() => expect(failedHits).toBeGreaterThanOrEqual(2));

    expect(screen.getByTestId('provider-alpha')).toBeTruthy();
    expect(screen.getByTestId('provider-model-custom-foo-1')).toBeTruthy();
    const stillDialog = screen.getByRole('dialog', { name: 'Price for custom-foo-1' });
    expect((within(stillDialog).getByLabelText('Input price (per 1M tokens)') as HTMLInputElement).value).toBe('12.34');
  });

  it('ProviderSettings keeps old list with notice on 500 and replaces it with ErrorState on 4xx (A/E)', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'Alpha Relay',
      kind: 'openai-compatible',
      base_url: 'https://alpha.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: null,
      model_prices: {},
      locality: 'remote',
      local: false,
    });

    let mode: 'ok' | '500' | '403' = 'ok';
    const origFetch = backend.fetch;
    backend.fetch = async (input, init) => {
      const method = (init.method ?? 'GET').toUpperCase();
      if (method === 'GET' && /\/api\/providers(?:\?|$)/.test(input)) {
        if (mode === '500') {
          return new Response(JSON.stringify({ error: { code: 'internal', message: 'server error' } }), {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (mode === '403') {
          return new Response(JSON.stringify({ error: { code: 'permission_denied', message: 'forbidden' } }), {
            status: 403,
            headers: { 'Content-Type': 'application/json' },
          });
        }
      }
      return origFetch(input, init);
    };

    renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Model providers' });
    await within(section).findByTestId('provider-alpha');

    // 500 -> old list stays + notice with retry
    mode = '500';
    window.dispatchEvent(new Event('focus'));
    const notice = await within(section).findByRole('status');
    expect(within(section).getByTestId('provider-alpha')).toBeTruthy();
    expect(within(notice).getByRole('button', { name: 'Try again' })).toBeTruthy();

    // 403 -> old list replaced by ErrorState
    mode = '403';
    window.dispatchEvent(new Event('focus'));
    await within(section).findByRole('alert');
    expect(within(section).queryByTestId('provider-alpha')).toBeNull();
  });

  it('ProviderModelsPanel keeps old list with notice on 500 and replaces it with ErrorState on 4xx (A/E)', async () => {
    const backend = createMockBackend();
    backend.state.providers.push({
      id: 'alpha',
      label: 'Alpha Relay',
      kind: 'openai-compatible',
      base_url: 'https://alpha.example.com/v1',
      configured: true,
      key_present: true,
      enabled: true,
      region: null,
      preset: null,
      custom: true,
      price_multiplier: null,
      model_prices: { 'custom-foo-1': { input: 1, output: 2, currency: 'USD' } },
      locality: 'remote',
      local: false,
    });
    backend.state.providerModels.alpha = {
      base_url: 'https://alpha.example.com/v1',
      fetched_at: '2026-12-27T18:00:00Z',
      ids: ['custom-foo-1'],
    };

    let mode: 'ok' | '500' | '404' = 'ok';
    const origFetch = backend.fetch;
    backend.fetch = async (input, init) => {
      const method = (init.method ?? 'GET').toUpperCase();
      if (method === 'GET' && /\/api\/providers\/alpha\/models(?:\?|$)/.test(input)) {
        if (mode === '500') {
          return new Response(JSON.stringify({ error: { code: 'internal', message: 'server error' } }), {
            status: 500,
            headers: { 'Content-Type': 'application/json' },
          });
        }
        if (mode === '404') {
          return new Response(
            JSON.stringify({
              error: { code: 'models.provider_not_found', message: 'missing provider', details: { provider: 'alpha' } },
            }),
            { status: 404, headers: { 'Content-Type': 'application/json' } },
          );
        }
      }
      return origFetch(input, init);
    };

    const { user } = renderApp(wsPath('/settings'), { backend });
    const card = await screen.findByTestId('provider-alpha');
    await user.click(within(card).getByRole('button', { name: 'Models and prices for Alpha Relay' }));
    const panel = await within(card).findByTestId('provider-models-alpha');
    await within(panel).findByTestId('provider-model-custom-foo-1');

    // 500 -> old models stay + notice with retry
    mode = '500';
    window.dispatchEvent(new Event('focus'));
    const notice = await within(panel).findByRole('status');
    expect(within(panel).getByTestId('provider-model-custom-foo-1')).toBeTruthy();
    expect(within(notice).getByRole('button', { name: 'Try again' })).toBeTruthy();

    // 404 -> old models replaced by ErrorState
    mode = '404';
    window.dispatchEvent(new Event('focus'));
    await within(panel).findByRole('alert');
    expect(within(panel).queryByTestId('provider-model-custom-foo-1')).toBeNull();
  });
});
