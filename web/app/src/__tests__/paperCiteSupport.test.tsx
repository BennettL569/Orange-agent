import { screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

afterEach(() => localStorage.removeItem(LOCALE_STORAGE_KEY));

describe('paper citation support panel', () => {
  it('shows no report, estimate, starts a check, shows running banner and disables button while active', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0002'));
    const panel = await screen.findByRole('region', { name: 'Citation support' });
    expect(within(panel).getByTestId('cite-support-intro').textContent).toMatch(/not been measured on real papers/i);
    const estimateEl = await within(panel).findByTestId('cite-support-estimate');
    expect(estimateEl.textContent).toContain('3 citation pairs');
    expect(estimateEl.textContent).toContain('2 planned model calls');
    expect(within(panel).getByText(/No citation support check has been run/i)).toBeTruthy();

    const startBtn = within(panel).getByRole('button', { name: 'Check citation support' }) as HTMLButtonElement;
    expect(startBtn.disabled).toBe(false);

    await user.click(startBtn);
    const posts = requestsTo(backend, 'POST', /\/papers\/W0002\/cite-support$/);
    expect(posts).toHaveLength(1);
    expect(posts[0]?.body).toEqual({ refresh: false });

    const banner = await within(panel).findByTestId('cite-support-job');
    expect(banner.textContent).toContain('0/3 pairs');
    const jobLink = within(banner).getByRole('link', { name: 'Open job' });
    expect(jobLink.getAttribute('href')).toMatch(/\/explore\/J\d+$/);
    expect((within(panel).getByRole('button', { name: 'Check citation support' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('orders results, renders weak not_found without error colour, marks stale items, collapses supported, and renders model text as text', async () => {
    const { user } = renderApp(wsPath('/papers/W0001'));
    const panel = await screen.findByRole('region', { name: 'Citation support' });
    const list = await within(panel).findByTestId('cite-support-items');

    // Exact A2 order: contradicted (S1), full-text not_found (S2), partly_supported (S3), weak not_found (S4), cannot_check (S5)
    const ids = within(list)
      .getAllByRole('article')
      .map((el) => el.getAttribute('data-testid'));
    expect(ids).toEqual([
      'cite-support-item-S1',
      'cite-support-item-S2',
      'cite-support-item-S3',
      'cite-support-item-S4',
      'cite-support-item-S5',
    ]);

    // Weak not_found (S4): weak-evidence wording and NO danger/red error colour
    const s4 = within(list).getByTestId('cite-support-item-S4');
    expect(within(s4).getByTestId('cite-support-weak-S4').textContent).toMatch(/Weak evidence/i);
    const s4Verdict = within(s4).getByTestId('cite-support-verdict-S4').innerHTML;
    expect(s4Verdict).not.toMatch(/red-|danger/);

    // Stale mark only on S3 (the only item absent from `fresh`)
    expect(within(list).getByTestId('cite-support-stale-S3').textContent).toContain('Changed since');
    expect(within(list).queryByTestId('cite-support-stale-S1')).toBeNull();
    expect(within(list).queryByTestId('cite-support-stale-S4')).toBeNull();

    // Lowered cannot_check (S5) shows reason and proposed verdict
    const s5Reason = within(list).getByTestId('cite-support-reason-S5').textContent ?? '';
    expect(s5Reason).toMatch(/not found verbatim/i);
    expect(s5Reason).toMatch(/Supported/i);

    // Model text in S1 is rendered as plain text, never as HTML or Markdown links
    const s1 = within(list).getByTestId('cite-support-item-S1');
    expect(s1.textContent).toContain('[link](https://example.invalid)');
    expect(s1.textContent).toContain('<script>alert(1)</script>');
    expect(s1.querySelector('a')).toBeNull();
    expect(s1.querySelector('script')).toBeNull();

    // Supported items (S6) are collapsed by default and revealed on open
    const supported = within(panel).getByTestId('cite-support-supported') as HTMLDetailsElement;
    expect(supported.open).toBe(false);
    await user.click(within(supported).getByText('Supported (1)'));
    expect(supported.open).toBe(true);
    expect(within(supported).getByTestId('cite-support-item-S6').textContent).toContain('@li2021fourier');
  });

  it('does not call an item without a key changed (nothing to compare with)', async () => {
    const backend = createMockBackend();
    const w1 = backend.state.papers.find((p) => p.detail.id === 'W0001')!;
    w1.citeSupport.report!.items.find((i) => i.id === 'S5')!.key = null;
    w1.citeSupport.fresh = ['S1', 'S2', 'S4', 'S6'];
    renderApp(wsPath('/papers/W0001'), { backend });
    const panel = await screen.findByRole('region', { name: 'Citation support' });
    const list = await within(panel).findByTestId('cite-support-items');
    expect(within(list).queryByTestId('cite-support-stale-S5')).toBeNull();
    expect(within(list).getByTestId('cite-support-stale-S3')).toBeTruthy();
  });

  it('renders Chinese labels including weak evidence and stale mark in zh-CN', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    renderApp(wsPath('/papers/W0001'), { locale: 'zh-CN' });
    const panel = await screen.findByRole('region', { name: '引用支持度检查' });
    expect(within(panel).getByTestId('cite-support-intro').textContent).toContain('尚未在真实论文上测过质量');
    const list = await within(panel).findByTestId('cite-support-items');
    expect(within(list).getByTestId('cite-support-weak-S4').textContent).toContain('弱证据');
    expect(within(list).getByTestId('cite-support-stale-S3').textContent).toContain('此后已改动');
    expect(within(panel).getByTestId('cite-support-supported').textContent).toContain('支持（1）');
  });

  it('disables start for closed papers and read-only workspaces', async () => {
    const closedBackend = createMockBackend();
    const w2 = closedBackend.state.papers.find((p) => p.detail.id === 'W0002')!;
    w2.detail.status = 'cancelled';
    renderApp(wsPath('/papers/W0002'), { backend: closedBackend });
    const closedPanel = await screen.findByRole('region', { name: 'Citation support' });
    await within(closedPanel).findByTestId('cite-support-estimate');
    expect((within(closedPanel).getByRole('button', { name: 'Check citation support' }) as HTMLButtonElement).disabled).toBe(true);

    const roBackend = createMockBackend();
    roBackend.state.workspaces[0]!.read_only = true;
    roBackend.state.workspaces[0]!.read_only_reason = 'schema';
    const { unmount } = renderApp(wsPath('/papers/W0001'), { backend: roBackend });
    const roPanels = await screen.findAllByRole('region', { name: 'Citation support' });
    const roPanel = roPanels[roPanels.length - 1]!;
    await within(roPanel).findByTestId('cite-support-estimate');
    expect((within(roPanel).getByRole('button', { name: 'Check citation support' }) as HTMLButtonElement).disabled).toBe(true);
    unmount();
  });

  it('keeps usePaperJob unchanged for write/review jobs and shows cite_support as a paper job on ExplorePage', async () => {
    const backend = createMockBackend();
    backend.state.jobs.push(
      {
        id: 'J0090',
        kind: 'write',
        state: 'running',
        params: { paper_id: 'W0001' },
        created_at: '2026-11-28T11:30:00Z',
        updated_at: '2026-11-28T11:30:00Z',
        progress: {
          round: 0,
          max_rounds: 0,
          phase: 'drafting',
          agents: [],
          points_added: 0,
          points_dropped: 0,
          spent: 0.1,
          budget: 10,
          open_questions: 0,
          paper_id: 'W0001',
          sections_done: 1,
          sections_total: 4,
        },
        error: null,
        reason: null,
        has_report: false,
      },
      {
        id: 'J0091',
        kind: 'cite_support',
        state: 'running',
        params: { paper_id: 'W0001' },
        created_at: '2026-11-28T11:35:00Z',
        updated_at: '2026-11-28T11:35:00Z',
        progress: {
          round: 0,
          max_rounds: 0,
          phase: 'checking_support',
          agents: [],
          points_added: 0,
          points_dropped: 0,
          spent: 0.05,
          budget: 5,
          open_questions: 0,
          paper_id: 'W0001',
          pairs_done: 2,
          pairs_total: 6,
        },
        error: null,
        reason: null,
        has_report: false,
      },
    );

    // PaperDetailPage: paper-job banner still shows the writing job (not cite_support), while PaperCiteSupport shows J0091
    const first = renderApp(wsPath('/papers/W0001'), { backend });
    const paperJobBanner = await screen.findByTestId('paper-job');
    expect(paperJobBanner.textContent).toContain('J0090');
    expect(paperJobBanner.textContent).toContain('Paper writing');
    const csBanner = await screen.findByTestId('cite-support-job');
    expect(csBanner.textContent).toContain('J0091');
    expect(csBanner.textContent).toContain('2/6 pairs');
    first.unmount();

    // ExplorePage: cite_support counts as a paper job (paper link + pairs_done/pairs_total)
    renderApp(wsPath('/explore/J0091'), { backend });
    expect((await screen.findByTestId('job-paper-link')).getAttribute('href')).toMatch(/\/papers\/W0001$/);
    expect((await screen.findByTestId('stat-pairs')).textContent).toContain('2/6');
  });

  it('formats cite_support_checked entries in paper timeline in both languages', async () => {
    const backend = createMockBackend();
    const w1 = backend.state.papers.find((p) => p.detail.id === 'W0001')!;
    w1.detail.history = [
      ...(w1.detail.history ?? []),
      {
        seq: 99,
        ts: '2026-11-28T12:00:00Z',
        type: 'cite_support_checked',
        actor: { kind: 'agent', id: 'cite_support' },
        data: { pairs: 6, contradicted: 1, not_found: 2, supported: 1 },
      },
    ];
    const enView = renderApp(wsPath('/papers/W0001'), { backend, locale: 'en' });
    expect(await screen.findByText(/Citation support checked: 6 pairs \(1 contradicted, 2 not found, 1 supported\)/)).toBeTruthy();
    enView.unmount();

    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    renderApp(wsPath('/papers/W0001'), { backend, locale: 'zh-CN' });
    expect(await screen.findByText(/引用支持度检查：共 6 组（1 组矛盾，2 组未找到，1 组支持）/)).toBeTruthy();
  });

  it('cannot start a check before its estimate is shown', async () => {
    const backend = createMockBackend();
    backend.failNext('GET', /\/papers\/W0002\/cite-support$/, 500, 'internal', 'offline');
    const { user } = renderApp(wsPath('/papers/W0002'), { backend });
    const panel = await screen.findByRole('region', { name: 'Citation support' });
    await within(panel).findByRole('alert');
    const start = within(panel).getByRole('button', { name: 'Check citation support' }) as HTMLButtonElement;
    expect(start.disabled).toBe(true);
    await user.click(start);
    expect(requestsTo(backend, 'POST', /\/papers\/W0002\/cite-support$/)).toHaveLength(0);
  });

  it('says what a full-text "not found" means', async () => {
    renderApp(wsPath('/papers/W0001'));
    const panel = await screen.findByRole('region', { name: 'Citation support' });
    const item = await within(panel).findByTestId('cite-support-item-S2'); // full-text not_found
    expect(item.textContent).toMatch(/best-matching/i);
  });

  it('keeps the report own order instead of re-sorting by file, line and key', async () => {
    const backend = createMockBackend();
    const w1 = backend.state.papers.find((p) => p.detail.id === 'W0001')!;
    const base = w1.citeSupport.report!.items[0]!;
    w1.citeSupport.report!.items = [
      { ...base, id: 'S1', file: 'sections/method.tex', line: 20, citekey: 'zeta2025' },
      { ...base, id: 'S2', file: 'sections/abstract.tex', line: 1, citekey: 'alpha2025' },
      { ...base, id: 'S3', file: 'sections/method.tex', line: 5, citekey: 'beta2025' },
    ];
    w1.citeSupport.fresh = ['S1', 'S2', 'S3'];
    renderApp(wsPath('/papers/W0001'), { backend });
    const panel = await screen.findByRole('region', { name: 'Citation support' });
    const list = await within(panel).findByTestId('cite-support-items');
    const ids = within(list)
      .getAllByRole('article')
      .map((el) => el.getAttribute('data-testid'));
    expect(ids).toEqual(['cite-support-item-S1', 'cite-support-item-S2', 'cite-support-item-S3']);
  });

  it('shows the intact report with a plain note when a section file cannot be read', async () => {
    const backend = createMockBackend();
    const w1 = backend.state.papers.find((p) => p.detail.id === 'W0001')!;
    w1.citeSupport = {
      ...w1.citeSupport,
      fresh: null,
      estimate: null,
      source_error: {
        code: 'papers.source_unreadable',
        message: 'sections/introduction.tex of paper W0001 cannot be read (not_utf8)',
        details: { file: 'sections/introduction.tex', reason: 'not_utf8', paper: 'W0001' },
      },
    };
    renderApp(wsPath('/papers/W0001'), { backend });
    const panel = await screen.findByRole('region', { name: 'Citation support' });
    const note = await within(panel).findByTestId('cite-support-source-error');
    expect(note.textContent).toMatch(/not known which results are outdated/i);
    expect(note.textContent).toContain('sections/introduction.tex');
    // Intact report is rendered and no item is marked stale
    const list = await within(panel).findByTestId('cite-support-items');
    expect(within(list).getByTestId('cite-support-item-S1')).toBeTruthy();
    expect(within(list).queryByTestId('cite-support-stale-S1')).toBeNull();
    expect(within(list).queryByTestId('cite-support-stale-S3')).toBeNull();
    // Start button remains disabled
    expect((within(panel).getByRole('button', { name: 'Check citation support' }) as HTMLButtonElement).disabled).toBe(true);
  });
});
