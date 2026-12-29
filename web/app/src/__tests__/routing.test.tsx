import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath, WS_ID } from '../test/renderApp';

afterEach(() => localStorage.removeItem(LOCALE_STORAGE_KEY));

const CLAUDE = 'anthropic:claude-sonnet-4-5-20250929';
const DEEPSEEK = 'deepseek:deepseek-v3.2';
const QWEN = 'qwen:qwen3-max-2025-09-23';

const routingPuts = (backend: ReturnType<typeof createMockBackend>) => requestsTo(backend, 'PUT', /^\/models\/routing$/);

describe('model routing: the judge panel editor', () => {
  it('validates size and families live and saves the panel as typed', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Model routing' });
    const editor = await within(section).findByTestId('panel-editor-judge');
    // project scope starts empty: the check warns and Save is disabled
    const check = within(editor).getByTestId('panel-check-judge');
    expect(check.textContent).toMatch(/0 models from 0 families/);
    expect(check.className).toMatch(/amber/);
    expect((within(editor).getByRole('button', { name: 'Save panel: Judge panel' }) as HTMLButtonElement).disabled).toBe(true);

    const add = within(editor).getByLabelText('Add a model to the Judge panel');
    await user.selectOptions(add, CLAUDE);
    await user.selectOptions(add, DEEPSEEK);
    expect(check.textContent).toMatch(/2 models from 2 families/);
    expect((within(editor).getByRole('button', { name: 'Save panel: Judge panel' }) as HTMLButtonElement).disabled).toBe(true);
    await user.selectOptions(add, QWEN);
    expect(check.textContent).toMatch(/3 models from 3 families/);
    expect(check.className).not.toMatch(/amber/);

    const save = within(editor).getByRole('button', { name: 'Save panel: Judge panel' });
    expect((save as HTMLButtonElement).disabled).toBe(false);
    await user.click(save);
    await waitFor(() => expect(routingPuts(backend)).toHaveLength(1));
    expect(routingPuts(backend)[0]?.body).toEqual({
      scope: 'project',
      workspace: WS_ID,
      roles: {},
      panels: { judge: [CLAUDE, DEEPSEEK, QWEN] },
    });
    expect(await screen.findByText('Model for Judge panel saved.')).toBeTruthy();
  });

  it('ignores duplicates and removes members', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Model routing' });
    // app scope already has the three-member panel
    await user.click(within(section).getByRole('radio', { name: 'App defaults' }));
    const editor = await within(section).findByTestId('panel-editor-judge');
    await waitFor(() => expect(within(editor).getByTestId('panel-check-judge').textContent).toMatch(/3 models from 3 families/));
    const add = within(editor).getByLabelText('Add a model to the Judge panel');
    await user.selectOptions(add, CLAUDE); // already a member: ignored
    expect(within(editor).getAllByRole('listitem').filter((li) => li.textContent?.includes(CLAUDE))).toHaveLength(1);
    await user.click(within(editor).getByRole('button', { name: `Remove ${QWEN} from the Judge panel` }));
    expect(within(editor).getByTestId('panel-check-judge').textContent).toMatch(/2 models from 2 families/);
    expect(routingPuts(backend)).toHaveLength(0); // editing alone sends nothing
  });

  it('shows an ignored single-model value and removes it', async () => {
    const backend = createMockBackend();
    const judge = backend.state.routing.roles.find((r) => r.role === 'judge')!;
    judge.project = DEEPSEEK; // an old roles.judge value at project scope
    const { user } = renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Model routing' });
    const legacy = await within(section).findByTestId('panel-legacy-judge');
    expect(legacy.textContent).toMatch(/ignored/);
    await user.click(within(legacy).getByRole('button', { name: 'Remove the single model set for Judge panel' }));
    await waitFor(() => expect(routingPuts(backend)).toHaveLength(1));
    expect(routingPuts(backend)[0]?.body).toEqual({ scope: 'project', workspace: WS_ID, roles: { judge: null } });
  });
});

describe('model routing: the fallback editor', () => {
  it('adds, reorders, saves and clears the scope’s own fallbacks', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const row = (await screen.findByLabelText('Model for Explorer')).closest('tr')!;
    await user.click(within(row).getByRole('button', { name: 'Edit fallbacks of Explorer' }));
    const editor = within(row).getByTestId('fallback-editor-explorer');
    // the project's own list has one fallback (qwen)
    expect(within(editor).getAllByRole('listitem')).toHaveLength(1);
    const add = within(editor).getByLabelText('Add a fallback model for Explorer');
    await user.selectOptions(add, CLAUDE);
    expect(within(editor).getAllByRole('listitem')).toHaveLength(2);
    // move the new one up
    await user.click(within(editor).getByRole('button', { name: `Move ${CLAUDE} up` }));
    await user.click(within(editor).getByRole('button', { name: 'Save fallbacks of Explorer' }));
    await waitFor(() => expect(routingPuts(backend)).toHaveLength(1));
    expect(routingPuts(backend)[0]?.body).toEqual({
      scope: 'project',
      workspace: WS_ID,
      roles: {},
      fallbacks: { explorer: [CLAUDE, QWEN] },
    });

    await user.click(within(row).getByRole('button', { name: 'Clear fallbacks of Explorer' }));
    await waitFor(() => expect(routingPuts(backend)).toHaveLength(2));
    expect(routingPuts(backend)[1]?.body).toEqual({
      scope: 'project',
      workspace: WS_ID,
      roles: {},
      fallbacks: { explorer: null },
    });
  });

  it('notes a fallback equal to the main model as skipped', async () => {
    const backend = createMockBackend();
    const explorer = backend.state.routing.roles.find((r) => r.role === 'explorer')!;
    explorer.fallbacks_at = { app: null, project: [explorer.model!, QWEN] };
    explorer.fallbacks = [explorer.model!, QWEN];
    const { user } = renderApp(wsPath('/settings'), { backend });
    const row = (await screen.findByLabelText('Model for Explorer')).closest('tr')!;
    await user.click(within(row).getByRole('button', { name: 'Edit fallbacks of Explorer' }));
    const editor = within(row).getByTestId('fallback-editor-explorer');
    expect(within(editor).getByText(/same as the main model — skipped/)).toBeTruthy();
  });
});

describe('model routing: warnings (Part B)', () => {
  it('renders the unpinned note, hides pin.exact, and shows an invalid panel’s reason', async () => {
    const backend = createMockBackend();
    const judge = backend.state.routing.roles.find((r) => r.role === 'judge')!;
    judge.model = null;
    judge.source = 'unset';
    judge.from_panel = false;
    judge.panel = { app: null, project: null };
    judge.fallbacks = [];
    judge.warnings = [{ code: 'errors.models.panel_too_small', details: { panel: 'judge', size: 2, min_size: 3 } }];
    renderApp(wsPath('/settings'), { backend });
    // the explorer's unpinned alias note (fixture) is shown
    const explorerNotes = await screen.findByTestId('route-warnings-explorer');
    expect(explorerNotes.textContent).toMatch(/alias that can point to different models/);
    // pin.exact (orchestrator, fixture) is not rendered
    expect(screen.queryByTestId('route-warnings-orchestrator')).toBeNull();
    // the judge is unset, but its reason is shown
    const judgeNotes = screen.getByTestId('route-warnings-judge');
    expect(judgeNotes.textContent).toMatch(/has 2 models; it needs at least 3/);
  });
});

describe('model routing: server refusals and notes', () => {
  it('shows the localized error toast when the server refuses a panel save', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Model routing' });
    const editor = await within(section).findByTestId('panel-editor-judge');
    const add = within(editor).getByLabelText('Add a model to the Judge panel');
    await user.selectOptions(add, CLAUDE);
    await user.selectOptions(add, DEEPSEEK);
    await user.selectOptions(add, QWEN);
    backend.failNext('PUT', /^\/models\/routing$/, 422, 'models.panel_too_small', 'too small', { panel: 'judge', size: 2, min_size: 3 });
    await user.click(within(editor).getByRole('button', { name: 'Save panel: Judge panel' }));
    expect(await screen.findByText(/has 2 models; it needs at least 3/)).toBeTruthy();
  });

  it('shows a warning toast when the saved role has an unpinned alias', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const select = await screen.findByLabelText('Model for Explorer');
    // the fixture explorer already carries a models.pin.unpinned warning
    await user.selectOptions(select, CLAUDE);
    await waitFor(() => expect(routingPuts(backend)).toHaveLength(1));
    // the per-role note plus the extra warning toast after saving
    expect((await screen.findAllByText(/alias that can point to different models/)).length).toBeGreaterThanOrEqual(2);
  });

  it('clears the panel with panels: {judge: null}', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Model routing' });
    await user.click(within(section).getByRole('radio', { name: 'App defaults' }));
    const editor = await within(section).findByTestId('panel-editor-judge');
    await user.click(within(editor).getByRole('button', { name: 'Clear panel: Judge panel' }));
    await waitFor(() => expect(routingPuts(backend)).toHaveLength(1));
    expect(routingPuts(backend)[0]?.body).toEqual({ scope: 'app', roles: {}, panels: { judge: null } });
  });

  it('shows the from-app badge when fallbacks come from the app at project scope', async () => {
    renderApp(wsPath('/settings'));
    const row = (await screen.findByLabelText('Model for Orchestrator')).closest('tr')!;
    expect(within(row).getByText('from the app settings')).toBeTruthy();
  });

  it('flags a fallback equal to the configured (unpinned) primary as skipped', async () => {
    const backend = createMockBackend();
    const explorer = backend.state.routing.roles.find((r) => r.role === 'explorer')!;
    explorer.project = 'x:latest';
    explorer.model = DEEPSEEK; // the effective pinned primary differs from the configured value
    explorer.fallbacks_at = { app: null, project: ['x:latest', QWEN] };
    explorer.fallbacks = ['x:latest', QWEN];
    const { user } = renderApp(wsPath('/settings'), { backend });
    const row = (await screen.findByLabelText('Model for Explorer')).closest('tr')!;
    await user.click(within(row).getByRole('button', { name: 'Edit fallbacks of Explorer' }));
    const editor = within(row).getByTestId('fallback-editor-explorer');
    expect(within(editor).getByText(/same as the main model — skipped/)).toBeTruthy();
  });
});

describe('model routing: the review panel editor', () => {
  it('asks for two models of two families, the judge for three', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const editor = await screen.findByTestId('panel-editor-review_panel');
    expect(editor.textContent).toContain('Add at least 2 from at least 2 families.');
    const add = within(editor).getByLabelText('Add a model to the Review panel');
    const save = within(editor).getByRole('button', { name: 'Save panel: Review panel' }) as HTMLButtonElement;
    await user.selectOptions(add, CLAUDE);
    expect(within(editor).getByTestId('panel-check-review_panel').textContent).toContain('needs at least 2 models from at least 2 families');
    expect(save.disabled).toBe(true);
    await user.selectOptions(add, DEEPSEEK);
    expect(save.disabled).toBe(false);
    await user.click(save);
    await waitFor(() => expect(requestsTo(backend, 'PUT', /^\/models\/routing$/)[0]?.body).toMatchObject({ panels: { review_panel: [CLAUDE, DEEPSEEK] } }));
    expect(screen.getByTestId('panel-editor-judge').textContent).toContain('needs at least 3 models from at least 2 families');
  });

  it('uses 审稿团 for review_panel and 评审团 for judge in Chinese editor and errors', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const backend = createMockBackend();
    const rp = backend.state.routing.roles.find((r) => r.role === 'review_panel')!;
    rp.project = DEEPSEEK;
    rp.warnings = [{ code: 'errors.models.panel_too_small', details: { panel: 'review_panel', size: 1, min_size: 2 } }];
    renderApp(wsPath('/settings'), { backend, locale: 'zh-CN' });
    const rpEditor = await screen.findByTestId('panel-editor-review_panel');
    expect(rpEditor.textContent).toContain('保存审稿团');
    expect(rpEditor.textContent).toContain('清除项目审稿团后');
    expect(rpEditor.textContent).not.toContain('评审团');
    const rpWarnings = await screen.findByTestId('route-warnings-review_panel');
    expect(rpWarnings.textContent).toContain('审稿团');
    expect(rpWarnings.textContent).not.toContain('评审团');
    const judgeEditor = screen.getByTestId('panel-editor-judge');
    expect(judgeEditor.textContent).toContain('保存评审团');
    expect(judgeEditor.textContent).toContain('清除项目评审团后');
  });
});
