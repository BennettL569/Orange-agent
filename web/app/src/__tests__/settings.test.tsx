import { act, screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { qk } from '../api/keys';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { OneTimeSecret } from '../lib/secret';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, WS_ID, wsPath } from '../test/renderApp';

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
    await user.click(await screen.findByRole('button', { name: 'Add relay' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add a relay or custom endpoint' });
    await user.type(within(dialog).getByLabelText('API key'), KEY);
    await user.click(within(dialog).getByRole('button', { name: 'Advanced' }));
    await user.type(within(dialog).getByLabelText('ID'), 'deepseek');
    await user.click(within(dialog).getByRole('button', { name: 'Add relay' }));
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

describe('venue data (evaluation basis, flags, ranking lists)', () => {
  it('marks stale, low-confidence and imported-rank targets, and saves the evaluation basis', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Target venues' });
    const ccfa = await within(section).findByTestId('target-ccf-a');
    expect(within(ccfa).getByText('Data may be outdated').getAttribute('title')).toBe('Expired fields: review_criteria');
    const cas = within(section).getByTestId('target-cas-q2');
    expect(within(cas).getByText('Low-confidence estimate').getAttribute('title')).toMatch(/no public review data/);

    const basis = within(section).getByTestId('evaluation-basis');
    // `cas` in orange.toml is the canonical `cas2025` in GET …/venues
    expect((within(basis).getByRole('checkbox', { name: /CAS journal ranking 2025/ }) as HTMLInputElement).checked).toBe(true);
    expect(within(basis).getByText('1 imported entry')).toBeTruthy();
    await user.click(within(basis).getByRole('checkbox', { name: /JCR quartile/ }));
    await waitFor(() => expect(requestsTo(backend, 'PATCH', /\/config$/)).toHaveLength(1));
    expect(requestsTo(backend, 'PATCH', /\/config$/)[0]?.body).toEqual({ venues: { systems: ['ccf', 'cas2025', 'jcr'] } });
    await waitFor(() => expect((within(basis).getByRole('checkbox', { name: /JCR quartile/ }) as HTMLInputElement).checked).toBe(true));
    await user.click(within(basis).getByRole('checkbox', { name: /CCF recommended list/ }));
    await waitFor(() => expect(backend.state.config.venues?.systems).toEqual(['cas2025', 'jcr']));
  });

  it('shows the imported rank of a venue target', async () => {
    const backend = createMockBackend();
    backend.state.config.venues!.targets.push({ id: 'cmame', priority: 'secondary' });
    renderApp(wsPath('/settings'), { backend });
    const row = await screen.findByTestId('target-cmame');
    expect(within(row).getByText('JCR Q1').getAttribute('title')).toBe('From your ranking lists');
  });

  it('lists, uploads and removes ranking lists', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Ranking lists' });
    const table = await within(section).findByTestId('rank-lists');
    expect(within(table).getByRole('rowheader', { name: 'JCR quartile' })).toBeTruthy();
    expect(within(table).getByText('JCR 2025')).toBeTruthy();

    // upload: a file without an edition column needs the edition
    const form = within(section).getByTestId('rank-import');
    const csv = 'name,issn,tier\nJournal of Computational Physics,0021-9991,Q1\nComputers & Structures,0045-7949,Q1\n';
    await user.upload(within(form).getByLabelText('CSV file'), new File([csv], 'jcr2025.csv', { type: 'text/csv' }));
    await user.selectOptions(within(form).getByLabelText('System'), 'jcr');
    await user.click(within(form).getByRole('button', { name: 'Import' }));
    expect((await within(form).findByRole('alert')).textContent).toMatch(/no edition column/);

    await user.type(within(form).getByLabelText('Edition'), 'JCR 2026');
    await user.type(within(form).getByLabelText('Licence (optional)'), 'Clarivate, licensed');
    await user.click(within(form).getByRole('button', { name: 'Import' }));
    const result = await within(form).findByTestId('ranking-result');
    expect(result.textContent).toMatch(/Imported 2 entries into JCR quartile \(JCR 2026\)/);
    expect(within(result).getByRole('note').textContent).toMatch(/JCR editions/);
    const req = requestsTo(backend, 'POST', /^\/venues\/imports$/).at(-1)!;
    expect(req.body).toMatchObject({
      filename: 'jcr2025.csv',
      system: 'jcr',
      edition: 'JCR 2026',
      license: 'Clarivate, licensed',
      workspace: backend.state.workspaces[0]!.id,
    });
    expect(atob((req.body as { content_base64: string }).content_base64)).toBe(csv);
    expect(req.headers.get('X-Orange-Client')).toBe('web');
    await waitFor(() => expect(within(within(section).getByTestId('rank-lists')).getByText('JCR 2026')).toBeTruthy());

    // remove, after a confirmation
    await user.click(within(section).getByRole('button', { name: 'Remove the list JCR quartile (JCR 2025)' }));
    const dialog = await screen.findByRole('dialog', { name: 'Remove this ranking list?' });
    await user.click(within(dialog).getByRole('button', { name: 'Remove' }));
    expect(await screen.findByText('JCR quartile (JCR 2025) removed.')).toBeTruthy();
    expect(requestsTo(backend, 'DELETE', /^\/venues\/imports\/jcr-jcr-2025$/)).toHaveLength(1);
    expect(backend.state.rankLists.map((l) => l.key)).toEqual(['jcr-jcr-2026']);
  });

  it('downloads open lists only on request, naming the hosts, with the CCF report and attribution', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Ranking lists' });
    const downloads = within(section).getByTestId('rank-downloads');
    // the hosts come from the server (GET /venues/imports → downloads), the S3 redirect target included
    expect(await within(downloads).findByText(/Contacts www\.ccf\.org\.cn, api\.openalex\.org, ccfddl\.com \(the official list/)).toBeTruthy();
    expect(within(downloads).getByText(/Contacts doaj\.org, doaj-live-journal-csv\.s3\.amazonaws\.com \(about 25 MB\)/)).toBeTruthy();
    expect(requestsTo(backend, 'POST', /^\/venues\/downloads\//)).toHaveLength(0);

    await user.click(within(downloads).getByRole('button', { name: 'Download the CCF list' }));
    const result = await within(downloads).findByTestId('ranking-result');
    expect(result.textContent).toMatch(/Saved 3 entries for CCF recommended list \(2026\)/);
    expect(within(result).getByTestId('ccf-report').textContent).toBe(
      'Official CCF list: used. Official entries: 3; matched with open data: 2; tier differences: 0; unconfirmed: 1.',
    );
    // every attribution of the mixed-source list, in the result and in the table
    expect(within(result).getAllByTestId('ranking-attribution').map((x) => x.textContent)).toEqual([
      'Data: official CCF list (ccf.org.cn), downloaded by you; not redistributed',
      'Data: ccf-deadlines (ccfddl.com), MIT licence',
    ]);
    await waitFor(() => expect(within(within(section).getByTestId('rank-lists')).getAllByTestId('rank-list-attribution')).toHaveLength(2));
    expect(requestsTo(backend, 'POST', /^\/venues\/downloads\/ccf$/)[0]?.body).toEqual({ workspace: backend.state.workspaces[0]!.id });
    await waitFor(() => expect(within(section).getByText('1 entry not confirmed by the official list')).toBeTruthy());

    // refused when the project's literature access is off
    backend.failNext('POST', /^\/venues\/downloads\/doaj$/, 409, 'venues.offline', 'offline');
    await user.click(within(downloads).getByRole('button', { name: 'Download the DOAJ list' }));
    expect((await within(downloads).findByRole('alert')).textContent).toMatch(/Downloads are off/);
  });

  it('imports the CCF list from a PDF the user saved, without the download route', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Ranking lists' });
    const downloads = within(section).getByTestId('rank-downloads');
    // the page to open in a browser comes from GET /venues/imports → official_pages
    const link = await within(downloads).findByRole('link', { name: 'Open the CCF page' });
    expect(link.getAttribute('href')).toBe('https://www.ccf.org.cn/Academic_Evaluation/By_category/');
    expect(link.getAttribute('target')).toBe('_blank');
    expect(link.getAttribute('rel')).toContain('noopener');
    expect(within(downloads).getByText(/The CCF site often refuses automatic downloads/)).toBeTruthy();
    // the file button names the open-data hosts it contacts (not the CCF site, which it never asks)
    const hostsLine = within(downloads).getByText(/ISSNs and conference data are fetched from/);
    expect(hostsLine.textContent).toContain('api.openalex.org');
    expect(hostsLine.textContent).toContain('ccfddl.com');
    expect(hostsLine.textContent).not.toContain('www.ccf.org.cn');

    const input = within(downloads).getByTestId('ccf-file') as HTMLInputElement;
    await user.upload(input, new File(['%PDF-1.4 synthetic'], 'ccf.pdf', { type: 'application/pdf' }));
    const result = await within(downloads).findByTestId('ranking-result');
    expect(result.textContent).toMatch(/Saved 3 entries for CCF recommended list \(2026\)/);
    expect(result.textContent).toMatch(/read from the PDF you provided/); // ccf_from_file, in the warnings list
    const req = requestsTo(backend, 'POST', /^\/venues\/imports\/ccf$/)[0]!;
    expect(atob((req.body as { content_base64: string }).content_base64)).toBe('%PDF-1.4 synthetic');
    expect((req.body as { workspace: string }).workspace).toBe(backend.state.workspaces[0]!.id);
    expect(req.headers.get('X-Orange-Client')).toBe('web');
    expect(requestsTo(backend, 'POST', /^\/venues\/downloads\/ccf$/)).toHaveLength(0);
    expect(input.value).toBe(''); // the same file can be chosen again

    // one result area: starting a download clears the upload's result
    await user.click(within(downloads).getByRole('button', { name: 'Download the CCF list' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /^\/venues\/downloads\/ccf$/)).toHaveLength(1));
    await waitFor(() => expect(within(downloads).getAllByTestId('ranking-result')).toHaveLength(1));
  });

  it('shows the worded reason when the chosen file is not the CCF list', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Ranking lists' });
    const downloads = within(section).getByTestId('rank-downloads');
    const input = within(downloads).getByTestId('ccf-file') as HTMLInputElement;
    await user.upload(input, new File(['<html>a page saved as .pdf</html>'], 'page.pdf', { type: 'application/pdf' }));
    const alert = await within(downloads).findByRole('alert');
    expect(alert.textContent).toMatch(/The file is not a PDF/);
    expect(alert.textContent).toContain('https://www.ccf.org.cn/Academic_Evaluation/By_category/');
    expect(requestsTo(backend, 'POST', /^\/venues\/imports\/ccf$/)).toHaveLength(1);
  });

  it('refuses a PDF larger than 10 MB without sending it', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Ranking lists' });
    const downloads = within(section).getByTestId('rank-downloads');
    const input = within(downloads).getByTestId('ccf-file') as HTMLInputElement;
    const big = new File([new Uint8Array(10 * 1024 * 1024 + 1)], 'big.pdf', { type: 'application/pdf' });
    await user.upload(input, big);
    const alert = await within(downloads).findByRole('alert');
    expect(alert.textContent).toMatch(/larger than 10 MB/);
    expect(requestsTo(backend, 'POST', /^\/venues\/imports\/ccf$/)).toHaveLength(0);

    // the result of an earlier file does not stay next to the refusal of this one
    await user.upload(input, new File(['%PDF-1.7 list'], 'ccf.pdf', { type: 'application/pdf' }));
    await within(downloads).findByText(/Saved \d+ entries/);
    await user.upload(input, big);
    expect((await within(downloads).findByRole('alert')).textContent).toMatch(/larger than 10 MB/);
    expect(within(downloads).queryByText(/Saved \d+ entries/)).toBeNull();
  });

  it('shows the two steps outside the collapsed warnings when the CCF site refuses the download', async () => {
    const backend = createMockBackend();
    backend.state.ccfRefused = true;
    const { user } = renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Ranking lists' });
    const downloads = within(section).getByTestId('rank-downloads');
    await within(downloads).findByText(/Contacts www\.ccf\.org\.cn/); // the button is enabled once hosts are known
    await user.click(within(downloads).getByRole('button', { name: 'Download the CCF list' }));
    const result = await within(downloads).findByTestId('ranking-result');
    expect(within(result).getByTestId('ccf-report').textContent).toMatch(/Official CCF list: not used/);
    const note = within(result).getByRole('note');
    expect(note.textContent).toMatch(/The official CCF list was NOT used/);
    expect(note.textContent).toContain('https://www.ccf.org.cn/Academic_Evaluation/By_category/');
    expect(note.textContent).toContain('--file');
    expect(note.closest('details')).toBeNull(); // visible without expanding anything
  });

  it('shows a kept official list without a Saved line when a refused download follows a file upload', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Ranking lists' });
    const downloads = within(section).getByTestId('rank-downloads');
    const input = within(downloads).getByTestId('ccf-file') as HTMLInputElement;
    await user.upload(input, new File(['%PDF-1.4 synthetic'], 'ccf.pdf', { type: 'application/pdf' }));
    await within(downloads).findByTestId('ranking-result'); // the upload stored the official list
    backend.state.ccfRefused = true;
    await user.click(within(downloads).getByRole('button', { name: 'Download the CCF list' }));
    const result = await within(downloads).findByTestId('ranking-result');
    const note = within(result).getByRole('note');
    expect(note.textContent).toMatch(/could not be downloaded again/);
    expect(note.closest('details')).toBeNull();
    expect(result.textContent).not.toMatch(/Saved .*CCF recommended list/); // a kept list was not written again
  });

  it('keeps a basis system whose list was removed untickable only one way', async () => {
    const backend = createMockBackend();
    backend.state.config.venues!.systems = ['ccf', 'cas', 'abdc'];
    const { user } = renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Target venues' });
    const row = await within(section).findByTestId('basis-abdc');
    const box = within(row).getByRole('checkbox') as HTMLInputElement;
    expect(box.checked).toBe(true);
    expect(box.disabled).toBe(false);
    expect(within(row).getByText('no list').getAttribute('title')).toMatch(/last imported list of this system was removed/);
    // adding another system resends the stale id, and the server accepts it
    await user.click(within(section).getByRole('checkbox', { name: /JCR quartile/ }));
    await waitFor(() => expect(backend.state.config.venues?.systems).toEqual(['ccf', 'cas2025', 'abdc', 'jcr']));
    await user.click(box);
    await waitFor(() => expect(requestsTo(backend, 'PATCH', /\/config$/).at(-1)?.body).toEqual({ venues: { systems: ['ccf', 'cas2025', 'jcr'] } }));
    await waitFor(() => expect(within(section).queryByTestId('basis-abdc')).toBeNull());
  });

  it('asks for the tier of a two-level list without a tier column', async () => {
    const backend = createMockBackend();
    backend.state.venues.available_systems!.push({ id: 'cssci', label: 'CSSCI', kind: 'ranked', tiers: ['core', 'extended'], data: 'user_import', imported: 0, custom: false });
    const { user } = renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Ranking lists' });
    const form = within(section).getByTestId('rank-import');
    const csv = '期刊名称,ISSN\n管理世界,1002-5502\n';
    await user.upload(within(form).getByLabelText('CSV file'), new File([csv], 'cssci.csv', { type: 'text/csv' }));
    await user.selectOptions(within(form).getByLabelText('System'), 'cssci');
    await user.type(within(form).getByLabelText('Edition'), '2025');
    await user.click(within(form).getByRole('button', { name: 'Import' }));
    expect((await within(form).findByRole('alert')).textContent).toMatch(/no tier column/);
    await user.type(within(form).getByLabelText('Tier'), 'core');
    await user.click(within(form).getByRole('button', { name: 'Import' }));
    await within(form).findByTestId('ranking-result');
    expect(requestsTo(backend, 'POST', /^\/venues\/imports$/).at(-1)?.body).toMatchObject({ system: 'cssci', edition: '2025', tier: 'core' });
  });

  it('shows a warning repeated by several written lists once', async () => {
    const backend = createMockBackend();
    // no `params` here on purpose: this exercises the fallback to the server-localized `message`
    const encoding = { code: 'encoding_fallback', row: null, message: 'Read as GB18030.' };
    const jcrNote = { code: 'jcr_year_warning', row: null, message: 'JCR editions are often labelled by data year.' };
    const original = backend.fetch;
    // an import that wrote two lists, each carrying the file's warnings
    backend.fetch = (async (input, init) => {
      const res = await original(input, init);
      if (init?.method === 'POST' && /\/venues\/imports(\?|$)/.test(String(input))) {
        const body = (await res.json()) as Record<string, unknown>;
        body.results = [
          { system: 'jcr', edition: 'JCR 2025', count: 1, total: 1, replaced: 0, skipped: 0, warnings: [encoding, jcrNote] },
          { system: 'sjr', edition: 'SJR 2024', count: 1, total: 1, replaced: 0, skipped: 0, warnings: [encoding, jcrNote] },
        ];
        return new Response(JSON.stringify(body), { status: 201, headers: { 'Content-Type': 'application/json' } });
      }
      return res;
    }) as typeof backend.fetch;
    const { user } = renderApp(wsPath('/settings'), { backend });
    const section = await screen.findByRole('region', { name: 'Ranking lists' });
    const form = within(section).getByTestId('rank-import');
    const csv = 'name,system,tier,edition\nA,jcr,Q1,JCR 2025\nB,sjr,Q2,SJR 2024\n';
    await user.upload(within(form).getByLabelText('CSV file'), new File([csv], 'mixed.csv', { type: 'text/csv' }));
    await user.click(within(form).getByRole('button', { name: 'Import' }));
    const result = await within(form).findByTestId('ranking-result');
    expect(within(result).getAllByRole('note')).toHaveLength(1);
    expect(within(result).getByText('Notes on the file (1)')).toBeTruthy();
  });

  it('renders ranking-import warnings in the UI language, from code + params', async () => {
    const backend = createMockBackend();
    const original = backend.fetch;
    // the server's message is only a fallback (here English); the UI renders venues.import.<code>
    backend.fetch = (async (input, init) => {
      const res = await original(input, init);
      if (init?.method === 'POST' && /\/venues\/imports(\?|$)/.test(String(input))) {
        const body = (await res.json()) as Record<string, unknown>;
        body.results = [
          {
            system: 'jcr',
            edition: 'JCR 2025',
            count: 1,
            total: 1,
            replaced: 0,
            skipped: 0,
            warnings: [
              { code: 'missing_field', row: 3, params: { row: 3, fields: 'tier' }, message: 'Row 3 skipped: missing tier.' },
              { code: 'jcr_year_warning', row: null, params: { edition: 'JCR 2025' }, message: 'JCR editions are often labelled by data year.' },
            ],
          },
        ];
        return new Response(JSON.stringify(body), { status: 201, headers: { 'Content-Type': 'application/json' } });
      }
      return res;
    }) as typeof backend.fetch;
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const { user } = renderApp(wsPath('/settings'), { backend, locale: 'zh-CN' });
    const section = await screen.findByRole('region', { name: '分级名单' });
    const form = within(section).getByTestId('rank-import');
    const csv = 'name,system,tier,edition\nA,jcr,Q1,JCR 2025\n';
    await user.upload(within(form).getByLabelText('CSV 文件'), new File([csv], 'jcr.csv', { type: 'text/csv' }));
    await user.click(within(form).getByRole('button', { name: '导入' }));
    const result = await within(form).findByTestId('ranking-result');
    expect(within(result).getByRole('note').textContent).toContain('JCR 的版本常按数据年份命名');
    expect(within(result).getByRole('note').textContent).toContain('JCR 2025');
    expect(within(result).getByText('第 3 行已跳过：缺少 tier。')).toBeTruthy();
    expect(within(result).queryByText(/Row 3 skipped/)).toBeNull();
    expect(within(result).getByText(/文件说明 \(1\)/)).toBeTruthy();
  });
});

describe('app defaults (GET/PATCH /config)', () => {
  it('saves machine-wide defaults through the app config endpoint', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'App defaults' });
    const agent = (await within(section).findByRole('combobox', { name: 'Default agent language' })) as HTMLSelectElement;
    expect(agent.value).toBe('en');
    await user.selectOptions(agent, 'zh-CN');
    await user.click(within(section).getByRole('checkbox', { name: /Record crash reports on this computer/ }));
    await user.click(within(section).getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('App defaults saved.')).toBeTruthy();
    const [req] = requestsTo(backend, 'PATCH', /^\/config$/);
    expect(req?.headers.get('X-Orange-Client')).toBe('web');
    expect(req?.body).toEqual({
      locale: { ui_locale: 'en', agent_language: 'zh-CN', paper_language: 'en' },
      telemetry: { crash_reports: true },
      notifications: { os: false },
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

describe('research options (PATCH …/config {points})', () => {
  it('loads the project values and saves a change', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Verification and questions' });
    expect((await within(section).findByRole('radio', { name: /Automatic/ }) as HTMLInputElement).checked).toBe(true);
    expect((within(section).getByLabelText('Default verification depth') as HTMLSelectElement).value).toBe('standard');
    expect((within(section).getByRole('radio', { name: /Balanced/ }) as HTMLInputElement).checked).toBe(true);
    const reviseToggle = within(section).getByRole('checkbox', { name: /Revise once after failed reasoning review/ }) as HTMLInputElement;
    expect(reviseToggle.checked).toBe(true);
    // the honest depth hint is shown under the select
    expect(within(section).getByTestId('research-depth-hint').textContent).toMatch(/Orange does not run experiments/);
    const save = within(section).getByRole('button', { name: 'Save' });
    expect((save as HTMLButtonElement).disabled).toBe(true); // unchanged

    await user.click(within(section).getByRole('radio', { name: /Manual/ }));
    await user.selectOptions(within(section).getByLabelText('Default verification depth'), 'deep');
    await user.click(within(section).getByRole('radio', { name: /Strict/ }));
    await user.click(reviseToggle);
    expect(reviseToggle.checked).toBe(false);
    expect((save as HTMLButtonElement).disabled).toBe(false);
    await user.click(save);
    expect(await screen.findByText('Settings saved.')).toBeTruthy();
    const reqs = requestsTo(backend, 'PATCH', /\/workspaces\/.*\/config$/);
    expect(reqs.at(-1)?.body).toEqual({
      points: { verify_mode: 'manual', verify_depth: 'deep', ask_policy: 'strict', revise_after_review: false },
      explore: { use_my_reasons: true },
    });
  });
});

describe('app defaults: desktop notifications', () => {
  it('sends the notifications toggle through the app config endpoint', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'App defaults' });
    const toggle = await within(section).findByRole('checkbox', { name: /Desktop notifications when a question is waiting/ });
    expect((toggle as HTMLInputElement).checked).toBe(false);
    await user.click(toggle);
    await user.click(within(section).getByRole('button', { name: 'Save' }));
    expect(await screen.findByText('App defaults saved.')).toBeTruthy();
    const [req] = requestsTo(backend, 'PATCH', /^\/config$/);
    expect(req?.body).toMatchObject({ notifications: { os: true } });
    expect(backend.state.appConfig.notifications?.os).toBe(true);
  });
});

describe('model routing: embedding and reranking roles', () => {
  it('lists only the models of the kind a role takes', async () => {
    renderApp(wsPath('/settings'));
    const options = (select: HTMLElement) =>
      Array.from((select as HTMLSelectElement).options)
        .map((o) => o.value)
        .filter((v) => v && v !== '__other__'); // "Other model…" is not a model
    expect(options(await screen.findByLabelText('Model for Embedder'))).toEqual(['ollama:bge-m3', 'local:qwen3-embedding-0.6b']);
    expect(options(screen.getByLabelText('Model for Reranker'))).toEqual(['ollama:bge-reranker-v2-m3', 'local:qwen3-reranker-0.6b']);
    const chat = options(screen.getByLabelText('Model for Explorer'));
    expect(chat).toContain('ollama:qwen3-8b');
    expect(chat).not.toContain('ollama:bge-m3');
    expect(chat).not.toContain('ollama:bge-reranker-v2-m3');
    expect(chat).not.toContain('local:qwen3-embedding-0.6b');
    expect(screen.getByTestId('route-hint-embedder').textContent).toMatch(/only embedding models are listed/);
    expect(screen.queryByTestId('route-hint-explorer')).toBeNull();
  });

  it("lists Orange's own local models under their reserved provider and says which are not installed", async () => {
    renderApp(wsPath('/settings'));
    const reranker = await screen.findByLabelText('Model for Reranker');
    const group = within(reranker).getByRole('group', { name: 'local' }); // always available: no "✕"
    expect(within(group).getByRole('option', { name: 'local:qwen3-reranker-0.6b (not installed)' })).toBeTruthy();
    const embedder = screen.getByLabelText('Model for Embedder');
    expect(within(embedder).getByRole('option', { name: 'local:qwen3-embedding-0.6b' })).toBeTruthy();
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
    await user.type(input, ' ollama:nomic-embed-text ');
    await user.click(within(screen.getByTestId('route-embedder-other')).getByRole('button', { name: 'Use' }));
    await waitFor(() => expect(requestsTo(backend, 'PUT', /^\/models\/routing$/)).toHaveLength(1));
    expect(requestsTo(backend, 'PUT', /^\/models\/routing$/)[0]?.body).toMatchObject({ scope: 'project', roles: { embedder: 'ollama:nomic-embed-text' } });
    await waitFor(() => expect((screen.getByLabelText('Model for Embedder') as HTMLSelectElement).value).toBe('ollama:nomic-embed-text'));
    expect(screen.queryByTestId('route-embedder-other')).toBeNull();
  });
});

describe('literature APIs (GET /apis: usage and rate-limit status)', () => {
  it('shows every literature service with its status, usage and credits; switches one on and tests it', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Literature and other APIs' });
    const sources = await within(section).findByTestId('api-group-source');
    expect(within(sources).getByText('Search sources')).toBeTruthy();
    const helpers = within(section).getByTestId('api-group-helper');
    expect(within(helpers).getByText('DataCite')).toBeTruthy();
    expect(within(helpers).getByText('OpenCitations')).toBeTruthy();

    // OpenAlex: requests and credits are different units
    const openalex = within(section).getByTestId('api-openalex');
    expect(within(openalex).getByText('OK')).toBeTruthy();
    expect(within(openalex).getByText(/312 requests today/)).toBeTruthy();
    expect(within(openalex).getByText(/OpenAlex credits left today: 98,760 of 100,000/)).toBeTruthy();
    // a back-off the service asked for, and a window the service reported
    const openreview = within(section).getByTestId('api-openreview');
    expect(within(openreview).getByText('Waiting 42 s')).toBeTruthy();
    expect(within(openreview).getByText(/asked Orange to slow down/)).toBeTruthy();
    expect(within(within(section).getByTestId('api-europepmc')).getByText(/18 of 20 requests left in the current window/)).toBeTruthy();
    expect(within(within(section).getByTestId('api-arxiv')).getByText(/At most one request every 3 s/)).toBeTruthy();
    // Unpaywall has no e-mail of its own but uses the Crossref / OpenAlex one: ready, not "needs an e-mail"
    const unpaywall = within(section).getByTestId('api-unpaywall');
    expect(within(unpaywall).queryByText('Needs a contact e-mail')).toBeNull();
    expect(within(unpaywall).getByText(/Uses me@example\.edu/)).toBeTruthy();
    expect(within(unpaywall).getByText(/Today: 0 \/ 100,000 requests/)).toBeTruthy();

    // Semantic Scholar: off, its terms shown; optional key shows neutral "No key (optional)", not green "Configured"
    const s2 = within(section).getByTestId('api-semantic_scholar');
    expect(within(s2).getByText('Off')).toBeTruthy();
    expect(within(s2).getByText('No key (optional)')).toBeTruthy();
    expect(within(s2).queryByText('Configured')).toBeNull();
    expect(within(s2).queryByTestId('api-not-in-project-sources')).toBeNull();
    expect(within(s2).getByText(/non-commercial use only/)).toBeTruthy();
    // Crossref (no key, takes mailto) keeps its Configured badge unchanged
    expect(within(within(section).getByTestId('api-crossref')).getByText('Configured')).toBeTruthy();
    const configRequestsBefore = requestsTo(backend, 'GET', /\/config$/).length;
    const toggle = within(s2).getByRole('checkbox', { name: 'Use Semantic Scholar' }) as HTMLInputElement;
    expect(toggle.checked).toBe(false);
    await user.click(toggle);
    expect(await screen.findByText('Semantic Scholar turned on.')).toBeTruthy();
    expect(requestsTo(backend, 'POST', /^\/apis$/)[0]?.body).toEqual({ id: 'semantic_scholar', kind: 'semantic_scholar', enabled: true });
    await waitFor(() => expect((within(within(section).getByTestId('api-semantic_scholar')).getByRole('checkbox') as HTMLInputElement).checked).toBe(true));
    // Still no key stored: neutral "No key (optional)", NOT green "Configured"; and warns it is missing from project sources without an extra config request
    const s2On = within(section).getByTestId('api-semantic_scholar');
    expect(within(s2On).getByText('No key (optional)')).toBeTruthy();
    expect(within(s2On).queryByText('Configured')).toBeNull();
    expect(within(s2On).getByTestId('api-not-in-project-sources').textContent).toMatch(/not in this project's literature sources/i);
    expect(requestsTo(backend, 'GET', /\/config$/).length).toBe(configRequestsBefore);
    // Saving a key switches the badge to "API key stored"
    await user.click(within(s2On).getByRole('button', { name: 'Configure Semantic Scholar' }));
    await user.type(within(s2On).getByLabelText('API key'), 'fake-s2-key');
    await user.click(within(s2On).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(within(within(section).getByTestId('api-semantic_scholar')).getByText('API key stored')).toBeTruthy());
    expect(within(within(section).getByTestId('api-semantic_scholar')).queryByText('No key (optional)')).toBeNull();
    // Adding semantic_scholar to this project's literature sources clears the notice
    const litSection = screen.getByRole('region', { name: 'Literature sources' });
    await user.click(within(litSection).getByRole('checkbox', { name: /^Semantic Scholar/ }));
    await waitFor(() => expect(within(within(section).getByTestId('api-semantic_scholar')).queryByTestId('api-not-in-project-sources')).toBeNull());

    // every row has a test button; services without a key or an e-mail have nothing to configure
    const arxiv = within(section).getByTestId('api-arxiv');
    expect(within(arxiv).queryByRole('button', { name: 'Configure arXiv' })).toBeNull();
    await user.click(within(arxiv).getByRole('button', { name: 'Test connection to arXiv' }));
    expect(await within(arxiv).findByText('Connected (180 ms)')).toBeTruthy();
    expect(requestsTo(backend, 'POST', /^\/apis\/arxiv\/test$/)).toHaveLength(1);
  });

  it("reads the project's sources only from what the page has fetched, and follows when they arrive", async () => {
    const errors = vi.spyOn(console, 'error').mockImplementation(() => undefined);
    const backend = createMockBackend();
    backend.state.apis.find((a) => a.kind === 'semantic_scholar')!.enabled = true;
    // the project's configuration arrives long after the list of the APIs
    let release = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    const answer = backend.fetch;
    backend.fetch = async (input, init) => {
      if (/\/workspaces\/[^/]+\/config$/.test(input)) await held;
      return answer(input, init);
    };
    const { queryClient } = renderApp(wsPath('/settings'), { backend });
    const row = await screen.findByTestId('api-semantic_scholar');
    expect(within(row).queryByTestId('api-not-in-project-sources')).toBeNull();
    release();
    expect(await within(row).findByTestId('api-not-in-project-sources')).toBeTruthy();
    const requests = () => requestsTo(backend, 'GET', /\/workspaces\/[^/]+\/config$/).length;
    expect(requests()).toBe(1);
    // a refetch of the page's own query (a config.changed event) is one request, and the row follows it
    backend.state.config.literature!.sources = ['openalex', 'semantic_scholar'];
    await act(() => queryClient.invalidateQueries({ queryKey: qk.config(WS_ID) }));
    await waitFor(() => expect(within(row).queryByTestId('api-not-in-project-sources')).toBeNull());
    expect(requests()).toBe(2);
    expect(errors.mock.calls.filter((c) => String(c[0]).includes('queryFn'))).toEqual([]);
  });

  it("chooses the project's literature sources, what may be sent and the DOI check (PATCH …/config)", async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Literature sources' });
    const s2 = (await within(section).findByRole('checkbox', { name: /^Semantic Scholar/ })) as HTMLInputElement;
    expect(s2.checked).toBe(false);
    // opt-in: the non-commercial terms are named next to the checkbox
    expect(within(section).getByText(/Non-commercial use only/)).toBeTruthy();
    expect((within(section).getByRole('checkbox', { name: /^Europe PMC/ }) as HTMLInputElement).checked).toBe(true);
    await user.click(s2);
    await waitFor(() => expect(requestsTo(backend, 'PATCH', /\/config$/)).toHaveLength(1));
    expect(requestsTo(backend, 'PATCH', /\/config$/)[0]?.body).toEqual({
      literature: { sources: ['openalex', 'crossref', 'arxiv', 'dblp', 'openreview', 'europepmc', 'semantic_scholar'] },
    });
    // listed for the project, but still off app-wide
    expect(await within(section).findByText(/Turned off under APIs/)).toBeTruthy();

    await user.click(within(section).getByRole('checkbox', { name: /^Confirm DOIs at their registry/ }));
    await waitFor(() => expect(requestsTo(backend, 'PATCH', /\/config$/)).toHaveLength(2));
    expect(requestsTo(backend, 'PATCH', /\/config$/)[1]?.body).toEqual({ literature: { doi_cross_check: false } });
    await user.selectOptions(within(section).getByLabelText('What may be sent'), 'off');
    await waitFor(() => expect(requestsTo(backend, 'PATCH', /\/config$/)).toHaveLength(3));
    expect(requestsTo(backend, 'PATCH', /\/config$/)[2]?.body).toEqual({ literature: { external_search: 'off' } });
  });
});
