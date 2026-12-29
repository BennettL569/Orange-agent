import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { createMockBackend } from '../mocks/backend';
import { MOCK_FULLTEXTS, entry } from '../mocks/referenceFixtures';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

afterEach(() => localStorage.removeItem(LOCALE_STORAGE_KEY));

const library = () => screen.findByRole('region', { name: 'Library' });

describe('reference library page', () => {
  it('lists the entries with their status, retraction check and full text, and filters them', async () => {
    const { user, backend } = renderApp(wsPath('/references'));
    expect(await screen.findByRole('heading', { level: 1, name: 'Reference library' })).toBeTruthy();
    expect(screen.getByRole('link', { name: 'References' })).toBeTruthy(); // workspace navigation
    const lib = await library();
    const fno = await within(lib).findByTestId('reference-li2021fourier');
    expect(within(fno).getByText('Verified')).toBeTruthy();
    expect(within(fno).getByText('Full text')).toBeTruthy();
    expect(fno.textContent).toContain('Verified by arXiv id');
    expect(fno.textContent).toContain('no DOI or PubMed id to check retraction against');
    const pinn = within(lib).getByTestId('reference-raissi2019physics');
    expect(within(pinn).getByText('Retraction re-check due')).toBeTruthy();
    expect(pinn.querySelector('a')?.getAttribute('href')).toBe('https://doi.org/10.1016/j.jcp.2018.10.045');
    const book = within(lib).getByTestId('reference-hopper1987handbook');
    expect(within(book).getByText('Not verified')).toBeTruthy();
    expect(book.textContent).toContain('No published work was found for “A handbook of structural monitoring practice”.');
    expect(within(lib).getByTestId('references-counts').textContent).toBe('3 works: 2 citable, 1 not verified, 0 retracted, 1 with full text');

    await user.selectOptions(within(lib).getByRole('combobox'), 'unverified');
    await waitFor(() => expect(within(lib).queryByTestId('reference-li2021fourier')).toBeNull());
    expect(within(lib).getByTestId('reference-hopper1987handbook')).toBeTruthy();
    expect(requestsTo(backend, 'GET', /\/references$/).at(-1)?.query.get('status')).toBe('unverified');
  });

  it('adds a work by DOI with verification', async () => {
    const { user, backend } = renderApp(wsPath('/references'));
    const form = await screen.findByRole('form', { name: 'Add a work' });
    await user.type(within(form).getByLabelText('DOI, arXiv id, dblp key, PubMed id, OpenReview id, OpenAlex id or title'), '10.1000/attn');
    await user.type(within(form).getByLabelText('Authors (optional)'), 'Ada Lovelace, Charles Babbage');
    await user.type(within(form).getByLabelText('Year'), '2021');
    await user.click(within(form).getByRole('button', { name: 'Verify and add' }));
    expect(await screen.findByText(/Verified and added as lovelace2021work\./)).toBeTruthy();
    const [add] = requestsTo(backend, 'POST', /\/references$/);
    expect(add?.body).toEqual({ text: '10.1000/attn', authors: ['Ada Lovelace', 'Charles Babbage'], year: 2021 });
    expect(add?.headers.get('X-Orange-Client')).toBe('web');
    expect(await within(await library()).findByTestId('reference-lovelace2021work')).toBeTruthy();
  });

  it('explains why a work was not added, and keeps it unverified when asked', async () => {
    const { user, backend } = renderApp(wsPath('/references'));
    const form = await screen.findByRole('form', { name: 'Add a work' });
    const input = within(form).getByLabelText('DOI, arXiv id, dblp key, PubMed id, OpenReview id, OpenAlex id or title');
    await user.type(input, '10.9999/nowhere');
    await user.click(within(form).getByRole('button', { name: 'Verify and add' }));
    const alert = await screen.findByTestId('add-reference-error');
    expect(alert.textContent).toContain('The work could not be verified, so it was not added.');
    expect(alert.textContent).toContain('No published work was found for “10.9999/nowhere”.');
    expect(alert.textContent).toContain('Physics-informed neural networks');
    expect(alert.textContent).toContain('keep it as unverified');
    await user.click(within(form).getByRole('checkbox'));
    await user.click(within(form).getByRole('button', { name: 'Verify and add' }));
    expect(await screen.findByText(/not verified: confirm it by hand before citing it\./)).toBeTruthy();
    expect(requestsTo(backend, 'POST', /\/references$/).at(-1)?.body).toEqual({ text: '10.9999/nowhere', allow_unverified: true });
  });

  it('confirms an unverified work by hand with a note', async () => {
    const { user, backend } = renderApp(wsPath('/references'));
    const book = await within(await library()).findByTestId('reference-hopper1987handbook');
    await user.click(within(book).getByRole('button', { name: 'Confirm by hand' }));
    const dialog = await screen.findByRole('dialog', { name: 'Confirm hopper1987handbook by hand' });
    const confirm = within(dialog).getByRole('button', { name: 'Confirm' });
    expect((confirm as HTMLButtonElement).disabled).toBe(true); // a note is required
    await user.type(within(dialog).getByLabelText('How you checked it'), 'Checked the library catalogue.');
    await user.click(confirm);
    expect(await screen.findByText('hopper1987handbook confirmed by hand.')).toBeTruthy();
    expect(requestsTo(backend, 'POST', /\/references\/hopper1987handbook\/confirm$/)[0]?.body).toEqual({
      note: 'Checked the library catalogue.',
      revision: 1,
    });
    await waitFor(() => expect(within(book).queryByRole('button', { name: 'Confirm by hand' })).toBeNull());
    expect(book.textContent).toContain('Verified by hand (confirmed by you)');
    expect(book.textContent).toContain('Note: Checked the library catalogue.');
  });

  it('re-checks the retraction status of the library', async () => {
    const { user, backend } = renderApp(wsPath('/references'));
    const pinn = await within(await library()).findByTestId('reference-raissi2019physics');
    await user.click(screen.getByRole('button', { name: 'Re-check retractions' }));
    const summary = await screen.findByTestId('retraction-summary');
    expect(summary.textContent).toContain('1 work checked, 0 checked recently and skipped; 0 retracted; no errors.');
    expect(requestsTo(backend, 'POST', /\/references:check-retractions$/)[0]?.body).toEqual({});
    await waitFor(() => expect(within(pinn).queryByText('Retraction re-check due')).toBeNull());
    await user.click(screen.getByRole('checkbox', { name: 'Also works checked in the last day' }));
    await user.click(screen.getByRole('button', { name: 'Re-check retractions' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/references:check-retractions$/)).toHaveLength(2));
    expect(requestsTo(backend, 'POST', /\/references:check-retractions$/)[1]?.body).toEqual({ force: true });
  });

  it('fetches open-access full text on request and shows it as plain text', async () => {
    const { user, backend } = renderApp(wsPath('/references'));
    const lib = await library();
    const pinn = await within(lib).findByTestId('reference-raissi2019physics');
    await user.click(within(pinn).getByRole('button', { name: 'Fetch the full text of raissi2019physics' }));
    expect(await screen.findByText('No open-access full text was found: the work has no arXiv id and no open-access PDF is known.')).toBeTruthy();

    const fno = within(lib).getByTestId('reference-li2021fourier');
    await user.click(within(fno).getByRole('button', { name: 'Fetch the full text of li2021fourier again' }));
    expect(await screen.findByText('Full text of li2021fourier saved (arXiv LaTeX source).')).toBeTruthy();
    expect(requestsTo(backend, 'POST', /\/references\/li2021fourier\/fulltext$/)[0]?.body).toEqual({ refresh: true });

    await user.click(within(fno).getByRole('button', { name: 'Read the full text of li2021fourier' }));
    const dialog = await screen.findByRole('dialog', { name: 'Full text of li2021fourier' });
    const text = await within(dialog).findByTestId('fulltext-text');
    expect(within(dialog).getByText(/li2021fourier\.md/).className).toContain('break-all');
    expect(text.tagName).toBe('PRE'); // third-party text is never rendered as Markdown or HTML
    expect(text.textContent).toContain('# Fourier Neural Operator for Parametric Partial Differential Equations');
  });

  it('offers no full-text download for a retracted work, but keeps an earlier text readable', async () => {
    const backend = createMockBackend();
    backend.state.references.push(
      entry({
        citekey: 'hopper2020gone',
        key: 'doi:10.1000/gone',
        title: 'Fabricated results on protein folding',
        doi: '10.1000/gone',
        arxiv: '2001.00001',
        status: 'retracted',
        verified: false,
        citable: false,
        retracted: true,
        retraction_checkable: true,
        retraction_checked_at: '2026-11-20T09:00:00Z',
        fulltext: {
          origin: 'arxiv_source',
          parsed: 'references/parsed/hopper2020gone.md',
          pdf: null,
          source_dir: 'references/parsed/hopper2020gone.source',
          chars: 4200,
          hidden_removed: {},
        },
        fulltext_available: true,
      }),
    );
    MOCK_FULLTEXTS.hopper2020gone = '# RETRACTED: Fabricated results on protein folding\n\n> RETRACTED: this work has been retracted.\n';
    const { user } = renderApp(wsPath('/references'), { backend });
    const gone = await within(await library()).findByTestId('reference-hopper2020gone');
    expect(within(gone).getByText('Retracted')).toBeTruthy();
    expect(within(gone).queryByRole('button', { name: /^Fetch the full text of hopper2020gone/ })).toBeNull();
    await user.click(within(gone).getByRole('button', { name: 'Read the full text of hopper2020gone' }));
    const dialog = await screen.findByRole('dialog', { name: 'Full text of hopper2020gone' });
    expect((await within(dialog).findByTestId('fulltext-text')).textContent).toContain('# RETRACTED: Fabricated results');
    expect(requestsTo(backend, 'POST', /\/references\/hopper2020gone\/fulltext$/)).toHaveLength(0);
  });

  it('removes an entry after asking', async () => {
    const { user, backend } = renderApp(wsPath('/references'));
    const lib = await library();
    const book = await within(lib).findByTestId('reference-hopper1987handbook');
    await user.click(within(book).getByRole('button', { name: 'Remove hopper1987handbook' }));
    const dialog = await screen.findByRole('dialog', { name: 'Remove hopper1987handbook?' });
    await user.click(within(dialog).getByRole('button', { name: 'Remove' }));
    await waitFor(() => expect(within(lib).queryByTestId('reference-hopper1987handbook')).toBeNull());
    const [removal] = requestsTo(backend, 'DELETE', /\/references\/hopper1987handbook$/);
    expect(removal?.query.get('revision')).toBe('1');
  });

  it('brings in the works the chosen research points name', async () => {
    const { user, backend } = renderApp(wsPath('/references'));
    const section = await screen.findByRole('region', { name: 'Works named by research points' });
    await user.click(await within(section).findByRole('checkbox', { name: /P0004/ }));
    await user.click(within(section).getByRole('button', { name: 'Add the works of 1 point' }));
    const result = await within(section).findByTestId('from-points-result');
    expect(result.textContent).toContain('Added');
    expect(result.textContent).toContain('DeepONet');
    expect(within(result).getByText(/DeepONet/).className).toContain('break-words');
    expect(result.querySelector('.font-mono')?.className).toContain('break-all');
    expect(requestsTo(backend, 'POST', /\/references:from-points$/)[0]?.body).toEqual({ points: ['P0004'] });
  });

  it('shows the Chinese texts', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    renderApp(wsPath('/references'), { locale: 'zh-CN' });
    expect(await screen.findByRole('heading', { level: 1, name: '文献库' })).toBeTruthy();
    const lib = await screen.findByRole('region', { name: '文献列表' });
    const book = await within(lib).findByTestId('reference-hopper1987handbook');
    expect(within(book).getByText('未核验')).toBeTruthy();
    expect(within(book).getByRole('button', { name: '手动确认' })).toBeTruthy();
  });
});

describe('paper page: the reference library', () => {
  it("adds the works the paper's points name", async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    const refs = await screen.findByRole('region', { name: 'Proposed references' });
    const box = await within(refs).findByTestId('paper-refs-from-points');
    await user.click(within(box).getByRole('button', { name: "Add the works this paper's points name" }));
    const result = await within(box).findByTestId('from-points-result');
    expect(within(result).getAllByText('Already there').length).toBeGreaterThan(0);
    expect(requestsTo(backend, 'POST', /\/references:from-points$/)[0]?.body).toEqual({ points: ['P0001'] });
    expect(within(box).getByRole('link', { name: 'Open the reference library' }).getAttribute('href')).toMatch(/\/references$/);
  });

  it('the citation check reports its retraction re-check', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    const checks = await screen.findByRole('region', { name: 'Numbers and citations' });
    await user.click(within(checks).getByRole('button', { name: 'Check citations' }));
    const summary = await within(checks).findByTestId('retraction-summary');
    expect(summary.textContent).toContain('0 works checked');
    expect(requestsTo(backend, 'POST', /\/papers\/W0001\/cite-check$/)[0]?.body).toEqual({});
  });
});
