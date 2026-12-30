import { screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

afterEach(() => localStorage.removeItem(LOCALE_STORAGE_KEY));

describe('paper Word export', () => {
  it('shows the one-way notice and last report, exports custom options, and downloads', async () => {
    const { user, backend } = renderApp(wsPath('/papers/W0001'));
    const panel = await screen.findByRole('region', { name: 'Word export' });
    expect(within(panel).getByTestId('word-one-way').textContent).toContain('Edits you make in Word do not come back');
    expect(within(panel).getByText('Word exported')).toBeTruthy();
    expect(within(panel).getByText('Style: chicago-author-date')).toBeTruthy();
    expect(within(panel).getByRole('list', { name: 'Warnings of the Word export' }).textContent).toContain('trim=1 2 3 4');
    expect(within(panel).getByText('3 layout-only commands were ignored and are counted in the report.')).toBeTruthy();
    expect(within(panel).getByTestId('word-download').getAttribute('href')).toMatch(/\/papers\/W0001\/word\/file$/);

    await user.selectOptions(within(panel).getByLabelText('Citation and reference style'), 'gb7714-2015-author-date');
    await user.click(within(panel).getByText('More options'));
    await user.type(within(panel).getByLabelText('Path of a custom .csl style (overrides the selection)'), '/tmp/custom.csl');
    await user.type(within(panel).getByLabelText('Path of a custom .docx template'), '/tmp/reference.docx');
    const button = within(panel).getByRole('button', { name: 'Export to Word' });
    expect(button.getAttribute('aria-busy')).toBe('false');
    await user.click(button);
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/papers\/W0001\/word$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/papers\/W0001\/word$/)[0]?.body).toEqual({
      csl: '/tmp/custom.csl',
      reference_doc: '/tmp/reference.docx',
      timeout_s: 120,
    });
    await within(panel).findByText('Style: custom');
    expect(backend.state.papers[0]!.detail.last_word?.reference_doc).toBe('custom');
    expect(within(panel).getByTestId('word-download').getAttribute('href')).toMatch(/\/papers\/W0001\/word\/file$/);
    expect(screen.getByTestId('paper-timeline').textContent).toContain('Word exported (custom)');
  });

  it('shows pandoc installation guidance when export is unavailable', async () => {
    const backend = createMockBackend();
    backend.failNext('POST', /\/papers\/W0001\/word$/, 424, 'papers.pandoc_not_found', 'pandoc is missing', {
      reason: 'missing',
      version: '',
      minimum: '3.1',
    });
    const { user } = renderApp(wsPath('/papers/W0001'), { backend });
    const panel = await screen.findByRole('region', { name: 'Word export' });
    await user.click(within(panel).getByRole('button', { name: 'Export to Word' }));
    const alert = await within(panel).findByRole('alert');
    expect(alert.textContent).toContain('brew install pandoc');
    expect(alert.textContent).toContain('sudo apt install pandoc');
    expect(alert.textContent).toContain('winget install --id JohnMacFarlane.Pandoc');
    expect(alert.textContent).toContain('https://pandoc.org/installing.html');
  });

  it('uses the Chinese texts and records a Chinese history entry', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const { user } = renderApp(wsPath('/papers/W0001'), { locale: 'zh-CN' });
    const panel = await screen.findByRole('region', { name: 'Word 导出' });
    expect(within(panel).getByTestId('word-one-way').textContent).toContain('在 Word 中所做的编辑不会传回 Orange');
    expect(within(panel).getByText('引用样式：chicago-author-date')).toBeTruthy();
    expect(within(panel).getByText('下载 DOCX')).toBeTruthy();
    await user.click(within(panel).getByRole('button', { name: '导出 Word' }));
    await screen.findByText('Word 导出成功（chicago-author-date）');
    expect(within(panel).getByText('更多选项')).toBeTruthy();
  });
});
