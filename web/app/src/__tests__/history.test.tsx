import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import type { SnapshotEntry } from '@orange/sdk';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('HistoryPage', () => {
  it('renders localized descriptions newest first with the current badge and hides git details when hide_git is true', async () => {
    const { container } = renderApp(wsPath('/history'));

    const first = await screen.findByTestId('history-item-0');
    const second = screen.getByTestId('history-item-1');
    const third = screen.getByTestId('history-item-2');
    const fourth = screen.getByTestId('history-item-3');

    // Newest version has the Current version badge and NO rollback button
    expect(within(first).getByText('Current version')).toBeTruthy();
    expect(within(first).queryByRole('button', { name: /Roll back to this version/ })).toBeNull();
    expect(within(first).getByText('Job J0002: Completed, Paper W0001 built')).toBeTruthy();

    // Older versions have localized descriptions and rollback buttons
    expect(within(second).getByText('Research point P0006 changed, Run R0002 marked For paper')).toBeTruthy();
    expect(within(second).getByRole('button', { name: /Roll back to this version/ })).toBeTruthy();

    // Commit with empty reasons falls back to subject
    expect(within(third).getByText('Add baseline FEM plate notes')).toBeTruthy();
    expect(within(fourth).getByText('Research direction set')).toBeTruthy();

    // hide_git: true → never show short commit ids, author names or "git"/"commit"
    const text = container.textContent ?? '';
    expect(text).not.toMatch(/a1b2c3d|e4f5a6b|9c8d7e6|1234abc/);
    expect(text).not.toContain('Alice Researcher');
    expect(text).not.toMatch(/\bgit\b|\bcommit\b/i);
  });

  it('shows short commit ids and author names when hide_git is false', async () => {
    const backend = createMockBackend();
    backend.state.history.hide_git = false;
    renderApp(wsPath('/history'), { backend });

    const meta0 = await screen.findByTestId('history-meta-0');
    expect(meta0.textContent).toContain('a1b2c3d');
    expect(meta0.textContent).toContain('Orange');

    const meta2 = screen.getByTestId('history-meta-2');
    expect(meta2.textContent).toContain('9c8d7e6');
    expect(meta2.textContent).toContain('Alice Researcher');
  });

  it('loads additional pages when clicking Load more', async () => {
    const backend = createMockBackend();
    const extra: SnapshotEntry[] = Array.from({ length: 52 }, (_, i) => {
      const hex = (i + 100).toString(16).padStart(7, '0');
      return {
        commit: `${hex}${'0'.repeat(33)}`,
        short: hex,
        at: `2026-11-${String(24 - Math.floor(i / 4)).padStart(2, '0')}T10:${String(i % 60).padStart(2, '0')}:00+00:00`,
        subject: `Orange snapshot: P${String(i + 10).padStart(4, '0')} changed`,
        author_name: 'Orange',
        by_orange: true,
        reasons: [{ kind: 'point', subject: `P${String(i + 10).padStart(4, '0')}` }],
      };
    });
    backend.state.history.items.push(...extra);

    const { user } = renderApp(wsPath('/history'), { backend });

    // First page loads 50 entries and shows Load more
    await screen.findByTestId('history-item-49');
    expect(screen.queryByTestId('history-item-50')).toBeNull();
    const loadMore = screen.getByRole('button', { name: 'Load more' });

    await user.click(loadMore);

    // Remaining 6 items (total 56) appear and Load more disappears
    await screen.findByTestId('history-item-55');
    expect(screen.queryByRole('button', { name: 'Load more' })).toBeNull();
    const historyGets = requestsTo(backend, 'GET', /\/history$/);
    expect(historyGets.map((r) => r.query.get('skip'))).toEqual(['0', '50']);
  });

  it('previews changed files and rolls back after confirmation, showing a toast and refetching the history', async () => {
    const backend = createMockBackend();
    backend.state.history.changedTotal = 5; // 3 listed + 2 more
    const targetCommit = backend.state.history.items[1]!.commit;
    const { user } = renderApp(wsPath('/history'), { backend });

    const second = await screen.findByTestId('history-item-1');
    await user.click(within(second).getByRole('button', { name: /Roll back to this version/ }));

    const dialog = await screen.findByRole('dialog');
    expect(await within(dialog).findByTestId('rollback-changed-count')).toHaveProperty('textContent', '5 files will change.');

    // Expand collapsible changed-files list
    await user.click(within(dialog).getByRole('button', { name: /Show file list/ }));
    const fileList = await within(dialog).findByTestId('rollback-file-list');
    expect(fileList.textContent).toContain('points/P0006.md');
    expect(fileList.textContent).toContain('restored to the earlier content');
    expect(fileList.textContent).toContain('notes/ablation-plan.md');
    expect(fileList.textContent).toContain('brought back');
    expect(fileList.textContent).toContain('papers/W0001/sections/method.tex');
    expect(fileList.textContent).toContain('removed (added later)');
    expect(within(dialog).getByTestId('rollback-more-files').textContent).toContain('…and 2 more files');

    // Confirm rollback → POST with { confirm: true }
    await user.click(within(dialog).getByRole('button', { name: 'Roll back' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const posts = requestsTo(backend, 'POST', new RegExp(`/history/${targetCommit}/rollback$`));
    expect(posts).toHaveLength(1);
    expect(posts[0]?.body).toEqual({ confirm: true });

    // Success toast mentions undo without leaking a commit hash (hide_git: true)
    const toast = await screen.findByText(/To undo, roll back to the version saved just before\./);
    expect(toast).toBeTruthy();

    // History refetched: new rolled_back and before_rollback entries at the top
    await waitFor(() => {
      const top = screen.getByTestId('history-item-0');
      expect(top.textContent).toContain('Rolled back to the version of 2026-11-26');
    });
    expect(screen.getByTestId('history-item-1').textContent).toContain('Saved before rolling back');
  });

  it('disables confirmation and shows the localized reason when jobs are active', async () => {
    const backend = createMockBackend();
    backend.state.history.activeJobs = ['J0002'];
    const { user } = renderApp(wsPath('/history'), { backend });

    const second = await screen.findByTestId('history-item-1');
    await user.click(within(second).getByRole('button', { name: /Roll back to this version/ }));

    const dialog = await screen.findByRole('dialog');
    const blockers = await within(dialog).findByTestId('rollback-blockers');
    expect(blockers.textContent).toContain('Stop or finish the active jobs first (J0002).');
    const confirmBtn = within(dialog).getByRole('button', { name: 'Roll back' }) as HTMLButtonElement;
    expect(confirmBtn.disabled).toBe(true);
  });

  it('displays an error alert inside the dialog when the rollback POST fails', async () => {
    const backend = createMockBackend();
    backend.failNext('POST', /\/history\/[^/]+\/rollback$/, 500, 'snapshots.failed', 'The rollback failed.');
    const { user } = renderApp(wsPath('/history'), { backend });

    const second = await screen.findByTestId('history-item-1');
    await user.click(within(second).getByRole('button', { name: /Roll back to this version/ }));

    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByTestId('rollback-changed-count');
    await user.click(within(dialog).getByRole('button', { name: 'Roll back' }));

    const alert = await within(dialog).findByRole('alert');
    expect(alert.textContent).toContain('The rollback failed and nothing was changed.');
    expect(screen.getByRole('dialog')).toBeTruthy();
  });

  it('shows an explanatory empty state for no_repo without mentioning git', async () => {
    const backend = createMockBackend();
    backend.state.history.status = 'no_repo';
    renderApp(wsPath('/history'), { backend });

    const box = await screen.findByTestId('history-no-repo');
    expect(box.textContent).toContain('This workspace has no version history: it was created without version control.');
    expect(box.textContent).not.toMatch(/\bgit\b/i);
  });

  it('shows the installation hint for unavailable and a note when auto_commit is off', async () => {
    const backend = createMockBackend();
    backend.state.history.status = 'unavailable';
    const { unmount } = renderApp(wsPath('/history'), { backend });

    const unavailable = await screen.findByTestId('history-unavailable');
    expect(unavailable.textContent).toContain('Version history needs git, which is not installed on this computer.');
    unmount();

    const backend2 = createMockBackend();
    backend2.state.history.auto_commit = false;
    renderApp(wsPath('/history'), { backend: backend2 });
    const note = await screen.findByTestId('history-auto-commit-off');
    expect(note.textContent).toContain("Automatic versions are turned off in this workspace's settings.");
  });

  it('mentions before_short in the rollback toast when hide_git is false and blocks rollback when read-only', async () => {
    const backend = createMockBackend();
    backend.state.history.hide_git = false;
    const { user, unmount } = renderApp(wsPath('/history'), { backend });

    const second = await screen.findByTestId('history-item-1');
    await user.click(within(second).getByRole('button', { name: /Roll back to this version/ }));
    const dialog = await screen.findByRole('dialog');
    await within(dialog).findByTestId('rollback-changed-count');
    await user.click(within(dialog).getByRole('button', { name: 'Roll back' }));

    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    const toast = await screen.findByText(/To undo, roll back to b0f0000 \(saved just before\)\./);
    expect(toast).toBeTruthy();
    unmount();

    const roBackend = createMockBackend();
    roBackend.state.workspaces[0]!.read_only = true;
    const ro = renderApp(wsPath('/history'), { backend: roBackend });
    const older = await screen.findByTestId('history-item-1');
    await ro.user.click(within(older).getByRole('button', { name: /Roll back to this version/ }));
    const roDialog = await screen.findByRole('dialog');
    const blockers = await within(roDialog).findByTestId('rollback-blockers');
    expect(blockers.textContent).toContain('This workspace was written by a newer version of Orange.');
    expect((within(roDialog).getByRole('button', { name: 'Roll back' }) as HTMLButtonElement).disabled).toBe(true);
  });

  it('renders localized Chinese descriptions in zh-CN locale', async () => {
    const backend = createMockBackend();
    backend.state.config.locale.ui_locale = 'zh-CN';
    renderApp(wsPath('/history'), { backend, locale: 'zh-CN' });

    const first = await screen.findByTestId('history-item-0');
    expect(within(first).getByText('当前版本')).toBeTruthy();
    expect(within(first).getByText('作业 J0002：已完成，编译了论文 W0001')).toBeTruthy();
    const second = screen.getByTestId('history-item-1');
    expect(within(second).getByText('研究点 P0006 已改动，实验运行 R0002 标记为 论文用')).toBeTruthy();
  });

  it('renders venue profile, target and experiment plan reasons in English and Chinese', async () => {
    const reasons = [
      { kind: 'venue_profile', subject: 'venue/mine', value: 'created' },
      { kind: 'venue_profile', subject: 'venue/mine', value: 'deleted' },
      { kind: 'venue_targets' },
      { kind: 'plan', subject: 'P0007', value: 'locked' },
      { kind: 'plan', subject: 'P0008', value: 'answered' },
    ];
    for (const [locale, expected] of [
      [
        'en',
        [
          'Venue profile venue/mine created',
          'Venue profile venue/mine deleted',
          'Target venues changed',
          'Experiment plan of P0007 locked',
          'Answers or verdict on the experiment plan of P0008 changed',
        ],
      ],
      [
        'zh-CN',
        [
          '创建了投稿目标画像 venue/mine',
          '删除了投稿目标画像 venue/mine',
          '投稿目标已更改',
          'P0007 的实验计划书已定稿',
          'P0008 的实验计划书：说明或结论有更新',
        ],
      ],
    ] as const) {
      const backend = createMockBackend();
      backend.state.config.locale.ui_locale = locale;
      backend.state.history.items.unshift({
        commit: 'cafe1234567890abcdef1234567890abcdef1234',
        short: 'cafe123',
        at: '2026-12-29T08:00:00Z',
        subject: 'Orange snapshot: venue profile venue/mine created',
        author_name: 'Orange',
        by_orange: true,
        reasons,
      });
      const { unmount } = renderApp(wsPath('/history'), { backend, locale });
      const top = await screen.findByTestId('history-item-0');
      for (const phrase of expected) expect(top.textContent).toContain(phrase);
      unmount();
    }
  });
});
