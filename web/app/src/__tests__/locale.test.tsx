import { screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { renderApp, wsPath } from '../test/renderApp';

describe('locale switch', () => {
  it('switches the whole UI to zh-CN and persists the choice', async () => {
    const { user } = renderApp(wsPath('/points'));
    expect(await screen.findByRole('link', { name: 'Research points' })).toBeTruthy();
    expect(await screen.findByRole('heading', { name: /^Verified\s*\d+$/ })).toBeTruthy(); // kanban column

    await user.selectOptions(screen.getByRole('combobox', { name: 'Interface language' }), 'zh-CN');

    await waitFor(() => expect(screen.getByRole('link', { name: '研究点' })).toBeTruthy());
    expect(screen.getByRole('heading', { name: /^已验证\s*\d+$/ })).toBeTruthy(); // domain label from points.json
    expect(screen.getAllByText('已验证（推理）').length).toBeGreaterThan(0);
    expect(screen.getByRole('combobox', { name: '界面语言' })).toBeTruthy();
    expect(localStorage.getItem(LOCALE_STORAGE_KEY)).toBe('zh-CN');
    expect(document.documentElement.lang).toBe('zh-CN');
  });
});
