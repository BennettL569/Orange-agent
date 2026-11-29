import { screen, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

afterEach(() => localStorage.removeItem(LOCALE_STORAGE_KEY));

describe('writing package (point detail)', () => {
  it('exports a zip package and shows where it went, a download link and the contents', async () => {
    const { user, backend } = renderApp(wsPath('/points/P0001'));
    const section = await screen.findByRole('region', { name: 'Writing package' });
    expect(within(section).queryByTestId('pack-unverified')).toBeNull(); // P0001 is verified
    await user.click(within(section).getByRole('button', { name: 'Export writing package' }));
    const status = await within(section).findByTestId('pack-result');
    expect(status.textContent).toContain('Written to papers/packs/writing-pack-P0001-20261128-120000.zip.');
    expect(status.textContent).toContain('2 verified references');
    const link = within(status).getByRole('link', { name: 'Download' });
    expect(link.getAttribute('href')).toMatch(/\/papers\/packs\/writing-pack-P0001-20261128-120000\.zip$/);
    const [req] = requestsTo(backend, 'POST', /^\/workspaces\/[^/]+\/papers:pack$/);
    expect(req?.body).toEqual({ points: ['P0001'], zip: true });
  });

  it('warns before and after exporting a point that is not verified', async () => {
    const { user } = renderApp(wsPath('/points/P0002'));
    const section = await screen.findByRole('region', { name: 'Writing package' });
    expect(within(section).getByTestId('pack-unverified').textContent).toContain('has not passed verification');
    await user.click(within(section).getByRole('button', { name: 'Export writing package' }));
    const warnings = await within(section).findByRole('list', { name: 'Warnings of the writing package' });
    expect(warnings.textContent).toContain('P0002 has not passed verification (status: Candidate).');
  });

  it('shows the Chinese texts', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    renderApp(wsPath('/points/P0001'), { locale: 'zh-CN' });
    const section = await screen.findByRole('region', { name: '写作包' });
    expect(within(section).getByRole('button', { name: '导出写作包' })).toBeTruthy();
  });
});

describe('cost baseline (settings → budget)', () => {
  it('shows the verification target check and the P50 / P90 table, and saves the target', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const section = await screen.findByRole('region', { name: 'Budget' });
    const baseline = await within(section).findByTestId('cost-baseline');
    expect(within(baseline).getByTestId('cost-target').textContent).toContain('Target met');
    const row = within(baseline).getByRole('rowheader', { name: 'Verification' }).closest('tr')!;
    expect(row.textContent).toContain('12');
    expect(row.textContent).toContain('3.1');
    expect(within(baseline).getByRole('columnheader', { name: 'Cost P90' })).toBeTruthy();
    expect(baseline.textContent).toContain('OpenAlex 46');
    const target = within(section).getByLabelText('Target cost of verifying one point, median (CNY)');
    await user.clear(target);
    await user.type(target, '4');
    await user.click(within(section).getByRole('button', { name: 'Save' }));
    await screen.findByText('Settings saved.');
    const patch = requestsTo(backend, 'PATCH', /^\/workspaces\/[^/]+\/config$/).at(-1);
    expect((patch?.body as { budget: { verify_cost_target: number } }).budget.verify_cost_target).toBe(4);
  });

  it('shows the Chinese texts', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    renderApp(wsPath('/settings'), { locale: 'zh-CN' });
    const section = await screen.findByRole('region', { name: '预算' });
    const baseline = await within(section).findByTestId('cost-baseline');
    expect(within(baseline).getByTestId('cost-target').textContent).toContain('达到目标');
    expect(within(baseline).getByRole('rowheader', { name: '每个研究点（含分摊）' })).toBeTruthy();
  });
});
