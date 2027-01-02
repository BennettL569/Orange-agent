import { act, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { qk } from '../api/keys';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { defaultExpiry, stateOwn, toForm, toProfile } from '../lib/profileForm';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, WS_ID, wsPath } from '../test/renderApp';

const PROFILE = /^\/venues\/profiles\/(venue|tier)\//;

const own = (extra: Record<string, unknown> = {}) => {
  const backend = createMockBackend();
  backend.state.ownProfiles.docs.set('venue/mine', {
    layer: 'workspace',
    revision: 1,
    doc: {
      id: 'venue/mine',
      kind: 'venue',
      name: { en: 'Mine' },
      venue_type: 'journal',
      discipline: 'cs',
      scope: { summary: { en: 'Things.' } },
      exemplars: ['10.1000/x'],
      notes: 'keep me',
      ...extra,
    },
  });
  backend.state.venues.profiles.push({ id: 'venue/mine', name: 'Mine', kind: 'venue', layer: 'workspace', editable: true });
  return backend;
};

const lastPut = (backend: ReturnType<typeof createMockBackend>) => requestsTo(backend, 'PUT', PROFILE).at(-1)!.body as { layer: string; replace: boolean; expected_revision?: string; profile: Record<string, unknown> & { name: unknown; evidence_bar: unknown; field_provenance: Record<string, unknown> } };

describe('own venue profiles', () => {
  it('creates a profile from an empty form with a Chinese name and sources, showing field errors', async () => {
    const { user, backend } = renderApp(wsPath('/venues/new'));
    await user.click(await screen.findByRole('button', { name: 'Continue' }));
    await user.type(await screen.findByLabelText('Name (Chinese)'), '我的期刊');
    await user.type(screen.getByLabelText('Summary (Chinese)'), '范围');
    await user.type(screen.getByLabelText('Minimum novelty (0–5)'), '9');
    backend.state.ownProfiles.nextErrors = [{ field: 'evidence_bar.N_min', code: 'less_than_equal', message: 'must be at most 5' }];
    await user.click(screen.getByRole('button', { name: 'Save' }));
    const summary = await screen.findByTestId('profile-errors');
    expect(screen.getByTestId('error-evidence_bar.N_min').textContent).toBe('must be at most 5');
    const input = screen.getByLabelText('Minimum novelty (0–5)');
    expect(input.getAttribute('aria-describedby')).toContain('pf-evidence_bar.N_min-error');
    await user.click(within(summary).getByRole('button', { name: 'Evidence bar' }));
    expect(document.activeElement).toBe(input);

    await user.clear(input);
    await user.type(input, '3');
    await user.click(screen.getByRole('button', { name: /Mark everything without a source/ }));
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.getByRole('heading', { level: 1, name: '我的期刊' })).toBeTruthy());
    const body = lastPut(backend);
    expect(body.layer).toBe('workspace');
    expect(body.profile.name).toEqual({ zh: '我的期刊' });
    expect(body.profile.evidence_bar).toEqual({ N_min: 3 });
    expect(Object.keys(body.profile.field_provenance).sort()).toEqual(['evidence_bar', 'scope']);
    expect(body.profile.field_provenance.scope).toMatchObject({ own_statement: true });
  });

  it('asks before replacing a built-in profile', async () => {
    const { user, backend } = renderApp(wsPath('/venues/new'));
    await user.type(await screen.findByLabelText('Name'), 'NeurIPS');
    await user.click(screen.getByRole('button', { name: 'Continue' }));
    await user.click(await screen.findByRole('button', { name: 'Save' }));
    const dialog = await screen.findByRole('dialog', { name: 'This id is already used' });
    expect(dialog.textContent).toContain('venue/neurips already exists (Built-in)');
    expect(lastPut(backend).replace).toBe(false);
    await user.click(within(dialog).getByRole('button', { name: 'Replace the existing profile' }));
    await waitFor(() => expect(lastPut(backend).replace).toBe(true));
  });

  it('keeps the input on a conflict and keeps fields the form does not show', async () => {
    const backend = own();
    const { user } = renderApp(wsPath('/venues/venue/mine/edit?layer=workspace'), { backend });
    const template = await screen.findByLabelText('Template');
    await user.type(template, 'LNCS');
    backend.state.ownProfiles.docs.get('venue/mine')!.revision = 7;
    await user.click(screen.getByRole('button', { name: 'Save' }));
    expect((await screen.findByTestId('profile-failure')).textContent).toContain('nothing was saved');
    expect((template as HTMLInputElement).value).toBe('LNCS');
    expect(lastPut(backend).expected_revision).toBe('r1');
    expect(lastPut(backend).profile).toMatchObject({ exemplars: ['10.1000/x'], notes: 'keep me', template: 'LNCS' });
    await user.click(screen.getByRole('button', { name: /load the saved profile/ }));
    await waitFor(() => expect((screen.getByLabelText('Template') as HTMLInputElement).value).toBe(''));
  });

  it.each([401, 500])('keeps what was typed when asking for the profile again fails with %i', async (status) => {
    const backend = own({ length: { pages: 9 } });
    const { fetch } = backend;
    let fails = false;
    backend.fetch = async (input, init) =>
      fails && /\/venues\/profiles\/venue\/mine/.test(input) ? Response.json({ error: { code: status === 401 ? 'auth.required' : 'internal', message: 'no' } }, { status }) : fetch(input, init);
    const { user, queryClient } = renderApp(wsPath('/venues/venue/mine/edit'), { backend });
    const pages = await screen.findByLabelText<HTMLInputElement>('Pages');
    await user.type(pages, '5');
    fails = true;
    await act(() => queryClient.refetchQueries({ queryKey: qk.venues(WS_ID) }));
    expect((await screen.findByTestId('not-current-notice')).textContent).toMatch(/^Could not refresh/);
    expect(pages.isConnected && pages.value).toBe('95');
  });

  it('says what the page limit counts, and shows it in words', async () => {
    const backend = own({ length: { pages: 9 } });
    const { user } = renderApp(wsPath('/venues/venue/mine/edit?layer=workspace'), { backend });
    const counts = await screen.findByLabelText<HTMLSelectElement>('The page limit counts');
    expect([...counts.options].map((o) => o.textContent)).toEqual(['Not stated', 'main text only', 'main text and references', 'everything']);
    expect(counts.value).toBe('');
    await user.selectOptions(counts, 'main_text');
    await user.type(screen.getByLabelText(/^Sections at the end that do not count/), 'ethics{Enter}reproducibility{Enter}');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    const shown = await screen.findByTestId('field-length');
    expect(lastPut(backend).profile.length).toEqual({ pages: 9, counts: 'main_text', uncounted_sections: ['ethics', 'reproducibility'] });
    expect(shown.textContent).toContain('The page limit counts: main text only');
    expect(shown.textContent).toContain('ethics, reproducibility');
  });

  it('says whether the reviewers see the author names', async () => {
    const backend = own({});
    const { user } = renderApp(wsPath('/venues/venue/mine/edit?layer=workspace'), { backend });
    const names = await screen.findByLabelText<HTMLSelectElement>('Reviewers see the author names');
    expect([...names.options].map((o) => o.textContent)).toEqual(['Not stated', 'yes', 'no (double-blind)']);
    await user.selectOptions(names, 'hidden');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    const shown = await screen.findByTestId('field-author_names');
    expect(lastPut(backend).profile.author_names).toBe('hidden');
    expect(shown.textContent).toContain('Reviewers see the author names');
    expect(shown.textContent).toContain('no (double-blind)');
  });

  it('leaves a loaded profile as it was when nothing is changed', () => {
    const profile = {
      id: 'tier/x',
      systems: { ccf: { tier: 'A', source: 'https://example.org/list', retrieved_at: '2026-11-27' }, ei: { tier: 'indexed', retrieved_at: '2026-11-27' } },
      scope: { summary: { en: 'S' } },
      name: { en: 'X' },
      evidence_bar: { N_min: 0, requires_experiment: false },
    };
    expect(toProfile(toForm(profile))).toEqual(profile);
  });

  it('states a rank without a source as the own statement, and leaves a sourced one alone', () => {
    const state = (rank: Record<string, unknown>) => toProfile(stateOwn(toForm({ id: 'tier/x', name: { en: 'X' }, systems: { school: rank } }), '2026-12-29'));
    for (const rank of [{ tier: 'A' }, { tier: 'A', retrieved_at: '2026-11-27' }]) {
      const out = state(rank);
      expect((out.field_provenance as Record<string, unknown>)['systems.school']).toEqual({ own_statement: true, retrieved_at: '2026-12-29' });
      expect(out.systems).toEqual({ school: { tier: 'A' } });
    }
    const sourced = { tier: 'A', source: 'https://example.org/list', retrieved_at: '2026-11-27' };
    expect(state(sourced)).toMatchObject({ systems: { school: sourced } });
    expect(state(sourced).field_provenance).not.toHaveProperty(['systems.school']);
  });

  it('saves the own statement of a rank of an existing profile', async () => {
    const backend = own({ systems: { school: { tier: 'A' } } });
    const { user } = renderApp(wsPath('/venues/venue/mine/edit?layer=workspace'), { backend });
    await user.click(await screen.findByRole('button', { name: /Mark everything without a source/ }));
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(requestsTo(backend, 'PUT', PROFILE)).toHaveLength(1));
    expect(lastPut(backend).profile.field_provenance['systems.school']).toMatchObject({ own_statement: true });
    expect(lastPut(backend).profile.systems).toEqual({ school: { tier: 'A' } });
  });

  it('names the ranks of the profile list with labels', async () => {
    const backend = createMockBackend();
    backend.state.venues.profiles.push({ id: 'venue/ranked', name: 'Ranked', kind: 'venue', systems: { pku_core: 'core', openalex: 'listed', school: 'A' } });
    renderApp(wsPath('/venues'), { backend });
    const list = await screen.findByTestId('venue-list');
    expect(list.textContent).not.toMatch(/PKU_CORE|OPENALEX listed/);
    expect(list.textContent).toContain('PKU core journals Core');
    expect(list.textContent).toContain('OpenAlex Listed');
    expect(list.textContent).toContain('school A');
  });

  it('lists the uses before deleting', async () => {
    const backend = own();
    backend.state.ownProfiles.usage = {
      targets: [{ workspace: 'w', workspace_name: 'Demo', target: 'venue/mine' }],
      points: [{ workspace: 'w', id: 'P0001', title: 'A point' }],
      verdicts: 2,
    };
    const { user } = renderApp(wsPath('/venues/venue/mine'), { backend });
    await user.click(await screen.findByTestId('profile-delete'));
    const dialog = await screen.findByRole('dialog', { name: 'Delete Mine?' });
    expect(dialog.textContent).toContain('Demo · venue/mine');
    expect(dialog.textContent).toContain('P0001 · A point');
    expect(dialog.textContent).toContain('2 past verdicts');
    await user.click(within(dialog).getByTestId('delete-confirm'));
    await waitFor(() => expect(requestsTo(backend, 'DELETE', PROFILE).at(-1)!.query.get('force')).toBe('true'));
    expect(await screen.findByTestId('venue-list')).toBeTruthy();
  });

  it('repairs a broken file', async () => {
    const backend = createMockBackend();
    backend.state.venues.broken = [{ layer: 'workspace', file: 'bad.yaml', errors: [{ field: '', code: 'yaml_syntax', message: 'The YAML cannot be read.' }] }];
    const { user } = renderApp(wsPath('/venues'), { backend });
    const row = await screen.findByTestId('broken-bad.yaml');
    expect(row.textContent).toContain('The YAML cannot be read.');
    await user.click(within(row).getByRole('button', { name: 'Edit text' }));
    const dialog = await screen.findByRole('dialog', { name: 'Repair bad.yaml' });
    const area = within(dialog).getByLabelText('File content (YAML)');
    await user.clear(area);
    await user.type(area, 'id: venue/fixed');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByTestId('broken-files')).toBeNull());
    expect(requestsTo(backend, 'PUT', /profile-files\/workspace\/bad\.yaml$/)[0]!.body).toEqual({ yaml: 'id: venue/fixed', expected_revision: 'f1' });
  });

  it('keeps the text of a repaired file and offers to replace the profile of the same id', async () => {
    const backend = createMockBackend();
    backend.state.venues.broken = [{ layer: 'workspace', file: 'bad.yaml', errors: [] }];
    backend.state.ownProfiles.fileCollision = ['builtin'];
    const { user } = renderApp(wsPath('/venues'), { backend });
    expect((await screen.findByTestId('broken-files')).textContent).toContain('Until the file is repaired');
    await user.click(within(screen.getByTestId('broken-bad.yaml')).getByRole('button', { name: 'Edit text' }));
    const dialog = await screen.findByRole('dialog', { name: 'Repair bad.yaml' });
    const area = within(dialog).getByLabelText('File content (YAML)') as HTMLTextAreaElement;
    await user.clear(area);
    await user.type(area, 'id: venue/neurips');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    const replace = await within(dialog).findByRole('button', { name: 'Replace the existing profile' });
    expect(dialog.textContent).toContain('venue/neurips already exists (Built-in)');
    expect(area.value).toBe('id: venue/neurips');
    await user.click(replace);
    await waitFor(() => expect(screen.queryByTestId('broken-files')).toBeNull());
    expect(requestsTo(backend, 'PUT', /profile-files\//).at(-1)!.body).toMatchObject({ yaml: 'id: venue/neurips', replace: true });
  });

  it('stops a second rank of one system instead of losing the first', async () => {
    const backend = own({ systems: { ccf: { tier: 'A' } } });
    const { user } = renderApp(wsPath('/venues/venue/mine/edit?layer=workspace'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Add a rank' }));
    await user.type(screen.getAllByLabelText(/^Rating system/)[1]!, 'ccf');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByTestId('profile-errors');
    expect(screen.getByTestId('error-systems.#1').textContent).toContain('already listed');
    expect(requestsTo(backend, 'PUT', PROFILE)).toHaveLength(0);
    expect(screen.getAllByLabelText(/^Rating system/)).toHaveLength(2);
  });

  it('shows errors at the tier they are about and at a whole group', async () => {
    const backend = own({ systems: { ccf: { tier: 'Z' } } });
    const { user } = renderApp(wsPath('/venues/venue/mine/edit?layer=workspace'), { backend });
    await screen.findByLabelText('Template');
    backend.state.ownProfiles.nextErrors = [
      { field: 'systems.ccf.tier', code: 'invalid_tier', message: 'not a tier' },
      { field: 'review_criteria', code: 'criteria_ids_twice', message: 'ids twice' },
    ];
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await screen.findByTestId('profile-errors');
    expect(screen.getByTestId('error-systems.ccf.tier').textContent).toBe('not a tier');
    expect(screen.getByTestId('error-review_criteria').textContent).toBe('ids twice');
    expect(document.getElementById('pf-review_criteria')!.getAttribute('aria-describedby')).toBe('pf-review_criteria-error');
  });

  it('shows the date a source expires when none is given', async () => {
    expect(defaultExpiry('ai_policy', 'journal', '2026-08-31')).toBe('2027-02-28');
    expect(defaultExpiry('scope', 'conference', '2026-12-01')).toBe('2027-12-01');
    expect(defaultExpiry('scope', 'journal', '9999-01-01')).toBe('9999-12-31');
    const backend = own({ field_provenance: { scope: { own_statement: true, retrieved_at: '2026-12-01' } } });
    renderApp(wsPath('/venues/venue/mine/edit?layer=workspace'), { backend });
    expect(await screen.findByText('Default: 2028-12-01')).toBeTruthy();
  });

  it('copies the definition that is shown, not the one that applies', async () => {
    const backend = own();
    const { user } = renderApp(wsPath('/venues/venue/mine'), { backend });
    await user.click(await screen.findByRole('link', { name: 'Copy' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /profiles\/draft$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /profiles\/draft$/)[0]!.body).toMatchObject({ source_id: 'venue/mine', source_layer: 'workspace' });
  });

  it('offers OpenAlex candidates in Chinese and says what is sent', async () => {
    const backend = createMockBackend();
    backend.state.config.locale.ui_locale = 'zh-CN';
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const { user } = renderApp(wsPath('/venues/new'), { backend, locale: 'zh-CN' });
    await user.click(await screen.findByLabelText('OpenAlex 查询'));
    expect(screen.getByText(/api\.openalex\.org/)).toBeTruthy();
    await user.type(screen.getByLabelText('期刊或会议名称，或 ISSN'), 'Things');
    await user.click(screen.getByRole('button', { name: '查询' }));
    const found = await screen.findByTestId('openalex-candidates');
    await user.click(within(found).getByRole('button', { name: /Journal of Things/ }));
    expect((await screen.findByLabelText('名称（英文）') as HTMLInputElement).value).toBe('Journal of Things');
    expect(requestsTo(backend, 'POST', /profiles\/draft$/).at(-1)!.body).toMatchObject({ from: 'openalex', openalex_id: 'S1' });
  });

  it('shows which fields an import left without a source, and marks own profiles in lists', async () => {
    const backend = own();
    const { user } = renderApp(wsPath('/venues'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Import a file' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import a profile' });
    await user.type(within(dialog).getByLabelText('File content (YAML)'), 'id: venue/theirs');
    await user.click(within(dialog).getByTestId('import-submit'));
    expect((await within(dialog).findByTestId('import-dropped')).textContent).toContain('scope');
  });

  it('names the profile and why a verdict is outdated on the point page', async () => {
    const backend = createMockBackend();
    const point = backend.state.points.find((p) => p.id === 'P0001')!;
    point.venue_fit = [
      {
        target_id: 'venue/gone',
        level: 'meets',
        gaps: [],
        confidence: 'low',
        profile_layer: 'user',
        profile_name: 'My old journal',
        profile_version: '2026.12.1',
        unconfirmed_fields: ['scope'],
      },
    ];
    point.outdated_verdicts = ['venue/gone'];
    point.outdated_reasons = { 'venue/gone': 'profile_changed' };
    renderApp(wsPath('/points/P0001'), { backend });
    const table = await screen.findByTestId('venue-fit-table');
    expect(table.className).toContain('min-w-[600px]');
    expect(table.parentElement?.className).toContain('overflow-x-auto');
    const row = within(table).getByTestId('venue-venue/gone');
    expect(row.querySelector('th')?.className).toContain('min-w-48');
    expect(row.textContent).toContain('My old journal');
    expect(within(row).getByTestId('venue-profile').textContent).toBe('Your own profile · All my projects · 2026.12.1');
    expect(within(row).getByTestId('venue-unconfirmed').textContent).toBe('No source recorded: Scope');
    expect(within(row).getByTestId('venue-outdated').textContent).toContain('profile changed');
  });

  it('stacks the venue-fit table on small screens so target, score and verdict fit at phone width', async () => {
    const backend = createMockBackend();
    renderApp(wsPath('/points/P0001'), { backend });
    const table = await screen.findByTestId('venue-fit-table');
    const tableTokens = table.className.split(/\s+/);
    expect(tableTokens).not.toContain('min-w-[600px]');
    expect(tableTokens).toContain('sm:min-w-[600px]');
    expect(tableTokens).toContain('max-sm:block');
    expect(table.querySelector('thead')?.className.split(/\s+/)).toContain('max-sm:sr-only');
    expect(table.querySelector('tbody')?.className.split(/\s+/)).toContain('max-sm:block');
    const row = within(table).getByTestId('venue-ccf-b');
    expect(row.className.split(/\s+/)).toContain('max-sm:grid');
    const targetTokens = row.querySelector('th')?.className.split(/\s+/) ?? [];
    expect(targetTokens).not.toContain('min-w-48');
    expect(targetTokens).toContain('sm:min-w-48');
    expect(targetTokens).toContain('max-sm:col-span-2');
    // no duplicated priority text that would confuse tests or assistive tech
    expect(within(row).getAllByText('Primary')).toHaveLength(1);
  });

  it('says it overwrites when the own profile of the same place has the id', async () => {
    const backend = own();
    const { user } = renderApp(wsPath('/venues/new'), { backend });
    await user.type(await screen.findByLabelText('Name'), 'Mine');
    await user.click(screen.getByRole('button', { name: 'Continue' }));
    await user.click(await screen.findByRole('button', { name: 'Save' }));
    const dialog = await screen.findByRole('dialog', { name: 'This id is already used' });
    expect(dialog.textContent).toContain('You already have a profile venue/mine here (This project). Replacing overwrites it');
    expect(dialog.textContent).not.toContain('keeps the original');
  });

  it.each([
    ['workspace', 'You already have a profile venue/theirs here (This project). Replacing overwrites it'],
    ['builtin', null],
  ])('says what replacing does on import (%s)', async (held, sentence) => {
    const backend = createMockBackend();
    backend.state.ownProfiles.importCollision = [held];
    const { user } = renderApp(wsPath('/venues'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Import a file' }));
    const dialog = await screen.findByRole('dialog', { name: 'Import a profile' });
    await user.type(within(dialog).getByLabelText('File content (YAML)'), 'id: venue/theirs');
    await user.click(within(dialog).getByTestId('import-submit'));
    await within(dialog).findByRole('alert');
    if (sentence) expect(dialog.textContent).toContain(sentence);
    else expect(dialog.textContent).not.toContain('Replacing overwrites it');
  });

  const verdict = { target_id: 'venue/mine', level: 'meets' as const, gaps: [], confidence: 'low' as const, profile_layer: 'workspace' as const, profile_name: 'Old name', profile_version: '1' };

  it.each([
    ['en', 'profile_changed', 'Profile changed since'],
    ['en', undefined, 'Made before the current evidence'],
    ['zh-CN', 'profile_changed', '画像已修改'],
    ['zh-CN', undefined, '早于当前证据'],
  ] as const)('gives the reason of an outdated verdict on the badge (%s, %s)', async (locale, reason, badge) => {
    const backend = own();
    backend.state.config.locale.ui_locale = locale;
    localStorage.setItem(LOCALE_STORAGE_KEY, locale);
    const point = backend.state.points.find((p) => p.id === 'P0001')!;
    point.venue_fit = [verdict];
    point.outdated_verdicts = ['venue/mine'];
    point.outdated_reasons = reason ? { 'venue/mine': reason } : {};
    renderApp(wsPath('/points/P0001'), { backend, locale });
    const mark = await screen.findByTestId('venue-outdated');
    expect(mark.firstElementChild!.textContent).toBe(badge);
  });

  it('names the judged profile, labels missing sources and words the disclaimer for own profiles', async () => {
    const backend = own();
    const point = backend.state.points.find((p) => p.id === 'P0001')!;
    point.venue_fit = [{ ...verdict, unconfirmed_fields: ['evidence_bar', 'weights', 'systems.ccf'] }];
    point.outdated_verdicts = ['venue/mine'];
    point.outdated_reasons = { 'venue/mine': 'profile_changed' };
    renderApp(wsPath('/points/P0001'), { backend });
    const row = await screen.findByTestId('venue-venue/mine');
    await waitFor(() => expect(within(row).getByTestId('venue-profile').textContent).toContain('Judged as: Old name'));
    expect(within(row).getByTestId('venue-unconfirmed').textContent).toBe('No source recorded: Evidence bar, Score weights, CCF recommended list');
    expect(screen.getByText(/your own profiles are your own estimates/)).toBeTruthy();
  });

  it('does not call a name in the other language a former name', async () => {
    const backend = own({ name: { en: 'Mine', zh: '我的期刊' } });
    const point = backend.state.points.find((p) => p.id === 'P0001')!;
    point.venue_fit = [{ ...verdict, profile_name: '我的期刊' }];
    point.outdated_verdicts = ['venue/mine'];
    point.outdated_reasons = { 'venue/mine': 'profile_changed' };
    renderApp(wsPath('/points/P0001'), { backend });
    const row = await screen.findByTestId('venue-venue/mine');
    await waitFor(() => expect(requestsTo(backend, 'GET', PROFILE)).toHaveLength(1));
    await waitFor(() => expect(within(row).getByTestId('venue-profile').textContent).not.toContain('Judged as'));
  });

  it('shows a profile with translated labels and no YAML keys', async () => {
    const backend = own({
      venue_type: 'journal',
      discipline: 'general',
      systems: { ccf: { tier: 'A', edition: '7th', source: 'https://example.org/ccf', retrieved_at: '2026-12-29' } },
      scope: { summary: { en: 'Things.', zh: '事物。' } },
      disclaimer: { en: 'Only English.' },
      article_types: ['full_paper'],
      review_criteria: [{ id: 'quality', name: { en: 'Quality', zh: '质量' }, weight: 0.5 }],
      evidence_bar: { N_min: 4, S_min: 0, requires_experiment: false },
      weights: { N: 0.5 },
      acceptance_rate: { value: 0.25, year: 2025 },
      ai_policy: { summary: 'Say so.', disclosure_required: true, disclosure_placement: ['methods'] },
      default_confidence: 'low',
      later_field: { some_key: 'kept' },
      field_provenance: { 'evidence_bar.N_min': { own_statement: true, retrieved_at: '2026-12-29' } },
    });
    backend.state.config.locale.ui_locale = 'zh-CN';
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    renderApp(wsPath('/venues/venue/mine'), { backend, locale: 'zh-CN' });
    const shown = (await screen.findByTestId('field-venue_type')).closest('dl')!.textContent!;
    for (const raw of ['N_min', 'S_min', 'requires_experiment', 'full_paper', 'journal', 'general', 'summary:', 'en:', 'tier:', 'methods', 'ccf:', 'disclosure_required', 'low'])
      expect(shown).not.toContain(raw);
    for (const label of ['期刊', '事物。', 'Only English.', '7th', '质量', '最低新颖性', '25%', '方法', '是']) expect(shown).toContain(label);
    expect(shown).not.toContain('最低重要性');
    expect(shown).not.toContain('要求实验');
    expect(shown).toContain('some_key: kept');
  });

  it('labels the badge of a field without a source', async () => {
    const backend = own({ evidence_bar: { N_min: 4 } });
    backend.state.ownProfiles.unconfirmed = ['evidence_bar'];
    renderApp(wsPath('/venues/venue/mine'), { backend });
    expect((await screen.findByTestId('field-evidence_bar')).textContent).toMatch(/^Evidence barNo source.*Minimum novelty \(0–5\): 4/);
  });

  it('leaves out an evidence bar that says nothing', async () => {
    const backend = own({ evidence_bar: { N_min: 0, S_min: 0, requires_experiment: false } });
    renderApp(wsPath('/venues/venue/mine'), { backend });
    await screen.findByTestId('field-venue_type');
    expect(screen.queryByTestId('field-evidence_bar')).toBeNull();
  });

  it('says how many values were left alone when marking own statements skips ranks with free-text or undated sources', async () => {
    const backend = own({
      systems: {
        ccf: { tier: 'A', source: 'CCF official list' },
        school: { tier: '1', source: 'https://example.org/school-list' },
        clean: { tier: 'B' },
      },
    });
    const { user, unmount } = renderApp(wsPath('/venues/venue/mine/edit?layer=workspace'), { backend });
    await user.click(await screen.findByRole('button', { name: /Mark everything without a source/ }));
    const note = await screen.findByTestId('state-own-note');
    expect(note.textContent).toContain('2 values');
    expect(note.textContent).toMatch(/correct their source by hand/i);
    unmount();

    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const zh = renderApp(wsPath('/venues/venue/mine/edit?layer=workspace'), { backend, locale: 'zh-CN' });
    await zh.user.click(await screen.findByRole('button', { name: /标记为本人陈述/ }));
    const zhNote = await screen.findByTestId('state-own-note');
    expect(zhNote.textContent).toContain('2');
    expect(zhNote.textContent).toContain('手动更正');
    localStorage.removeItem(LOCALE_STORAGE_KEY);
  });

  it('shows a file-already-exists headline instead of changed-since-opened on a case-collision conflict', async () => {
    const backend = createMockBackend();
    backend.failNext('PUT', PROFILE, 409, 'venues.profile_conflict', 'a file of this name already exists', {
      file: 'venue-mine.yaml',
      reason: 'file_exists',
    });
    const { user } = renderApp(wsPath('/venues/new'), { backend });
    await user.type(await screen.findByLabelText('Name'), 'Mine');
    await user.click(screen.getByRole('button', { name: 'Continue' }));
    await user.click(await screen.findByRole('button', { name: 'Save' }));
    const failure = await screen.findByTestId('profile-failure');
    expect(failure.textContent).toContain('venue-mine.yaml');
    expect(failure.textContent).toMatch(/already exists/i);
    expect(failure.textContent).not.toMatch(/changed since you opened it/i);
  });

  it('explains that a tier copy needs a tier/ id on the web form', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/venues/new?from=tier/ccf-a-ai-ml-conf'), { backend });
    const idInput = (await screen.findByLabelText('ID')) as HTMLInputElement;
    await user.clear(idInput);
    await user.type(idInput, 'venue/wrong-kind');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    const err = await screen.findByTestId('error-id');
    expect(err.textContent).toContain('a tier profile can only be copied to a tier/ id');
    expect(requestsTo(backend, 'PUT', /venues\/profiles\//)).toHaveLength(0);
  });

  it('sets a profile as a project target while keeping existing targets, shows when already a target, and disables read-only', async () => {
    const backend = own();
    backend.state.config.venues!.targets = [{ id: 'venue/neurips', priority: 'primary' }];
    const { user, unmount } = renderApp(wsPath('/venues/venue/mine'), { backend });
    const btn = (await screen.findByTestId('profile-set-target')) as HTMLButtonElement;
    expect(btn.textContent).toBe('Set as target');
    await waitFor(() => expect(btn.disabled).toBe(false));
    await user.click(btn);
    await screen.findByTestId('profile-is-target');
    const patches = requestsTo(backend, 'PATCH', /\/config$/);
    expect(patches).toHaveLength(1);
    expect(patches[0]!.body).toEqual({
      venues: {
        targets: [
          { id: 'venue/neurips', priority: 'primary' },
          { id: 'venue/mine', priority: 'primary' },
        ],
      },
    });
    expect(screen.queryByTestId('profile-set-target')).toBeNull();
    unmount();

    const roBackend = own();
    roBackend.state.workspaces[0]!.read_only = true;
    renderApp(wsPath('/venues/venue/mine'), { backend: roBackend });
    const roBtn = (await screen.findByTestId('profile-set-target')) as HTMLButtonElement;
    expect(roBtn.disabled).toBe(true);
  });
});
