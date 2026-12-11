import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

const rowNamed = async (name: string) => {
  const rows = await screen.findAllByTestId('skill-row');
  return rows.find((r) => within(r).queryByText(name))!;
};

describe('settings: skills', () => {
  it('shows the banner when a copied built-in changed', async () => {
    renderApp(wsPath('/settings'));
    const banner = await screen.findByTestId('skills-banner', {}, { timeout: 3000 });
    expect(banner.textContent).toMatch(/built-in skill you copied changed/);
  });

  it('copies a built-in to my skills (override)', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const row = await rowNamed('novelty-check');
    await user.click(within(row).getByRole('button', { name: 'Copy to my skills' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/skills\/novelty-check\/override$/)).toHaveLength(1));
    const body = requestsTo(backend, 'POST', /\/skills\/novelty-check\/override$/)[0]!.body as { scope: string };
    expect(body.scope).toBe('user');
  });

  it('opens the diff dialog with the two diffs', async () => {
    const { user } = renderApp(wsPath('/settings'));
    const row = await rowNamed('venue-fit-review');
    await user.click(within(row).getByRole('button', { name: 'Show changes' }));
    const dialog = await screen.findByTestId('skill-diff', {}, { timeout: 3000 });
    expect(within(dialog).getByText(/What changed in the built-in since you copied it/)).toBeTruthy();
    expect(within(dialog).getByText(/Your copy against the built-in now/)).toBeTruthy();
    // the +/- signs are kept in the text
    expect(dialog.textContent).toContain('+Check the venue scope against the target list.');
    expect(dialog.textContent).toContain('-Check the venue scope loosely.');
  });

  it('follows the update (take the new built-in) after confirming the edits are replaced', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const row = await rowNamed('venue-fit-review');
    await user.click(within(row).getByRole('button', { name: 'Take the new built-in version' }));
    // locally modified: a confirmation says the edits will be replaced
    expect(await screen.findByText(/Replace your edits\?/)).toBeTruthy();
    expect(requestsTo(backend, 'POST', /\/skills\/venue-fit-review\/override$/)).toHaveLength(0); // no POST until confirmed
    await user.click(screen.getByRole('button', { name: 'Replace' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/skills\/venue-fit-review\/override$/)).toHaveLength(1));
    const body = requestsTo(backend, 'POST', /\/skills\/venue-fit-review\/override$/)[0]!.body as { overwrite: boolean };
    expect(body.overwrite).toBe(true);
    // the resulting row no longer flags a change, the banner is gone, and the diff is empty
    await waitFor(() => expect(screen.queryByTestId('skills-banner')).toBeNull());
    const updatedRow = await rowNamed('venue-fit-review');
    expect(within(updatedRow).queryByText('built-in changed')).toBeNull();
    await user.click(within(updatedRow).getByRole('button', { name: 'Show changes' }));
    const dialog = await screen.findByTestId('skill-diff', {}, { timeout: 3000 });
    expect(within(dialog).getAllByText(/No differences/).length).toBeGreaterThanOrEqual(1);
  });

  it('a removed built-in copy shows a note, keeps Show changes, and is not counted by the banner', async () => {
    renderApp(wsPath('/settings'));
    const row = await rowNamed('legacy-helper');
    expect(within(row).getByTestId('skill-removed-note').textContent).toMatch(/no longer ships with Orange/);
    expect(within(row).queryByRole('button', { name: 'Take the new built-in version' })).toBeNull();
    expect(within(row).queryByRole('button', { name: 'Keep my copy' })).toBeNull();
    expect(within(row).getByRole('button', { name: 'Show changes' })).toBeTruthy();
    // the banner counts only the changed (not removed) copy: venue-fit-review, not legacy-helper
    const banner = await screen.findByTestId('skills-banner', {}, { timeout: 3000 });
    expect(banner.textContent).toMatch(/1 built-in skill you copied changed/);
  });

  it('take always confirms, even for an unmodified copy (neutral text)', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    // copy novelty-check to my skills: an unmodified copy with a known override status
    const builtinRow = await rowNamed('novelty-check');
    await user.click(within(builtinRow).getByRole('button', { name: 'Copy to my skills' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/skills\/novelty-check\/override$/)).toHaveLength(1));
    // the user copy is the row that offers "Take" (the builtin row offers "Copy")
    const rows = await screen.findAllByTestId('skill-row');
    const copyRow = rows.find(
      (r) => within(r).queryByText('novelty-check') && within(r).queryByRole('button', { name: 'Take the new built-in version' }),
    )!;
    await user.click(within(copyRow).getByRole('button', { name: 'Take the new built-in version' }));
    expect(await screen.findByText(/Replace your copy of novelty-check with the built-in shipped now\?/)).toBeTruthy();
    expect(requestsTo(backend, 'POST', /\/skills\/novelty-check\/override$/)).toHaveLength(1); // still only the copy POST
    await user.click(screen.getByRole('button', { name: 'Replace' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/skills\/novelty-check\/override$/)).toHaveLength(2));
  });

  it('take confirms with the edits-lost text when the override status failed to load', async () => {
    const backend = createMockBackend();
    backend.failNext('GET', /\/skills\/overrides$/, 500, 'internal', 'oops');
    const { user } = renderApp(wsPath('/settings'), { backend });
    const row = await rowNamed('venue-fit-review');
    await user.click(within(row).getByRole('button', { name: 'Take the new built-in version' }));
    expect(await screen.findByText(/Replace your edits\?/)).toBeTruthy();
    expect(requestsTo(backend, 'POST', /\/skills\/venue-fit-review\/override$/)).toHaveLength(0);
  });

  it('diff file headers and hunk markers are not coloured as added/removed', async () => {
    const { user } = renderApp(wsPath('/settings'));
    const row = await rowNamed('venue-fit-review');
    await user.click(within(row).getByRole('button', { name: 'Show changes' }));
    const dialog = await screen.findByTestId('skill-diff', {}, { timeout: 3000 });
    const header = within(dialog).getByText('--- user/venue-fit-review/SKILL.md');
    expect(header.className).not.toMatch(/emerald|red/);
    const hunk = within(dialog).getAllByText('@@ -1,3 +1,3 @@')[0]!;
    expect(hunk.className).not.toMatch(/emerald|red/);
    const added = within(dialog).getAllByText('+Check the venue scope against the target list.')[0]!;
    expect(added.className).toMatch(/emerald/);
    const removed = within(dialog).getByText('-Check the venue scope loosely.');
    expect(removed.className).toMatch(/red/);
  });

  it('keeps my copy', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const row = await rowNamed('venue-fit-review');
    await user.click(within(row).getByRole('button', { name: 'Keep my copy' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/skills\/venue-fit-review\/keep$/)).toHaveLength(1));
  });

  it('shows the stage badge with the localized stage name', async () => {
    renderApp(wsPath('/settings'));
    const verifyRow = await rowNamed('novelty-check');
    expect(within(verifyRow).getByText('Stage: Verification')).toBeTruthy();
    const venueRow = await rowNamed('venue-fit-review');
    expect(within(venueRow).getByText('Stage: Venue fit')).toBeTruthy();
  });

  it('shows the stage badge in Chinese', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    renderApp(wsPath('/settings'), { locale: 'zh-CN' });
    const verifyRow = await rowNamed('novelty-check');
    expect(within(verifyRow).getByText('阶段：验证')).toBeTruthy();
    const venueRow = await rowNamed('venue-fit-review');
    expect(within(venueRow).getByText('阶段：期刊适配')).toBeTruthy();
  });

  it('falls back to the raw stage code for an unknown stage', async () => {
    const backend = createMockBackend();
    backend.chatSkills.skills.push({ ...backend.chatSkills.skills[0]!, name: 'odd-stage', stage: 'mystery_stage' });
    renderApp(wsPath('/settings'), { backend });
    const row = await rowNamed('odd-stage');
    expect(within(row).getByText('Stage: mystery_stage')).toBeTruthy();
  });

  it('reviews and confirms scripts, sending expected_sha256, then withdraws', async () => {
    const { user, backend } = renderApp(wsPath('/settings'));
    const row = await rowNamed('my-runner');
    await user.click(within(row).getByRole('button', { name: 'Review scripts' }));
    const dialog = await screen.findByTestId('skill-scripts', {}, { timeout: 3000 });
    expect(within(dialog).getByText('scripts/run.py')).toBeTruthy();
    expect(within(dialog).getByText(/Orange never runs skill scripts automatically/)).toBeTruthy();
    await user.click(screen.getByRole('button', { name: 'Confirm scripts' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/skills\/my-runner\/confirm$/)).toHaveLength(1));
    const body = requestsTo(backend, 'POST', /\/skills\/my-runner\/confirm$/)[0]!.body as { expected_sha256: string };
    expect(body.expected_sha256).toBe('d'.repeat(64));

    // once confirmed, the row offers to withdraw
    const confirmedRow = await rowNamed('my-runner');
    const withdraw = await within(confirmedRow).findByRole('button', { name: 'Withdraw confirmation' }, { timeout: 3000 });
    await user.click(withdraw);
    await waitFor(() => expect(requestsTo(backend, 'DELETE', /\/skills\/my-runner\/confirm$/)).toHaveLength(1));
  });
});