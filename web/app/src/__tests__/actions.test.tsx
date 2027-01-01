import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('point actions: errors that are not stale revisions', () => {
  it('shows the real reason for a 409 point.invalid_transition (not "changed elsewhere")', async () => {
    const backend = createMockBackend();
    backend.failNext('POST', /\/points\/P0002\/verify$/, 409, 'point.invalid_transition', 'not allowed', {
      status: 'candidate',
      action: 'verify',
      reason: 'paused',
    });
    const { user } = renderApp(wsPath('/points'), { backend });
    const card = await screen.findByTestId('card-P0002');
    await user.click(within(card).getByRole('button', { name: /Verify P0002/ }));
    const alert = await within(screen.getByTestId('card-P0002')).findByRole('alert');
    expect(alert.textContent).toMatch(/The point is paused\. Resume it first\./);
    expect(alert.textContent).not.toMatch(/changed elsewhere/);
    expect(within(alert).queryByRole('button', { name: 'Refresh' })).toBeNull();
  });

  it('falls back to errors.<code> with the envelope details', async () => {
    const backend = createMockBackend();
    backend.failNext('POST', /\/points\/P0002\/pin$/, 409, 'point.invalid_transition', 'not allowed', { reason: 'no_such_reason' });
    const { user } = renderApp(wsPath('/points'), { backend });
    const card = await screen.findByTestId('card-P0002');
    await user.click(within(card).getByRole('button', { name: /Pin P0002/ }));
    const alert = await within(screen.getByTestId('card-P0002')).findByRole('alert');
    expect(alert.textContent).toMatch(/This action is not possible for the research point in its current status\./);
  });

  it('does not offer Verify on a point that needs input', async () => {
    renderApp(wsPath('/points'));
    const card = await screen.findByTestId('card-P0003');
    expect(within(card).queryByRole('button', { name: /^Verify P0003/ })).toBeNull();
    expect(within(card).getByRole('button', { name: /^Archive P0003/ })).toBeTruthy();
  });

  it('offers and runs Verify for a non-stale rejected point with a pending revision on board and detail', async () => {
    // Without a pending revision, non-stale rejected P0005 has no Verify button
    const plain = createMockBackend();
    plain.state.jobs = plain.state.jobs.filter((j) => j.kind !== 'explore');
    const first = renderApp(wsPath('/points'), { backend: plain });
    const plainCard = await screen.findByTestId('card-P0005');
    expect(within(plainCard).queryByRole('button', { name: /^Verify P0005/ })).toBeNull();
    first.unmount();

    // With a pending revision from the server, Verify is offered on the board card and succeeds
    const boardBackend = createMockBackend();
    boardBackend.state.jobs = boardBackend.state.jobs.filter((j) => j.kind !== 'explore');
    boardBackend.state.points.find((p) => p.id === 'P0005')!.revision_pending = true;
    const { user, unmount } = renderApp(wsPath('/points'), { backend: boardBackend });
    const card = await screen.findByTestId('card-P0005');
    await user.click(within(card).getByRole('button', { name: /^Verify P0005/ }));
    await waitFor(() => expect(requestsTo(boardBackend, 'POST', /\/points\/P0005\/verify$/)).toHaveLength(1));
    await waitFor(() => expect(boardBackend.state.points.find((p) => p.id === 'P0005')!.status).toBe('queued'));
    expect(requestsTo(boardBackend, 'POST', /\/points:verify$/)[0]?.body).toEqual({ ids: ['P0005'] });
    unmount();

    // Same on the point detail page (PointActions fed from GET /points/{pid})
    const detailBackend = createMockBackend();
    detailBackend.state.jobs = detailBackend.state.jobs.filter((j) => j.kind !== 'explore');
    detailBackend.state.points.find((p) => p.id === 'P0005')!.revision_pending = true;
    const detail = renderApp(wsPath('/points/P0005'), { backend: detailBackend });
    const verifyBtn = await screen.findByRole('button', { name: /^Verify P0005/ });
    await detail.user.click(verifyBtn);
    await waitFor(() => expect(requestsTo(detailBackend, 'POST', /\/points\/P0005\/verify$/)).toHaveLength(1));
    await waitFor(() => expect(detailBackend.state.points.find((p) => p.id === 'P0005')!.status).toBe('queued'));
  });
});

describe('archiving a point: why, and whether the idea may come back', () => {
  const archives = (backend: ReturnType<typeof createMockBackend>, id: string) =>
    requestsTo(backend, 'POST', new RegExp(`/points/${id}/archive$`)).map((r) => r.body);

  it('asks first; Archive (also Enter) sends the reason and no block', async () => {
    const { user, backend } = renderApp(wsPath('/points'));
    const card = await screen.findByTestId('card-P0002');
    await user.click(within(card).getByRole('button', { name: /^Archive P0002/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Archive P0002?' });
    expect(archives(backend, 'P0002')).toHaveLength(0);
    const reason = within(dialog).getByLabelText('Why? (one sentence, optional)');
    expect(document.activeElement).toBe(reason);
    const never = within(dialog).getByRole('button', { name: 'Archive, never suggest again' });
    const hint = document.getElementById(never.getAttribute('aria-describedby')!)!;
    expect(hint.textContent).toBe('Orange also drops lightly reworded versions. The same idea in completely different words can still come up.');
    await user.type(reason, ' only another benchmark table {Enter}');
    await waitFor(() => expect(archives(backend, 'P0002')).toEqual([{ revision: expect.any(Number), reason: 'only another benchmark table' }]));
    expect(await screen.findByText('P0002 archived. You can restore it from the archive.')).toBeTruthy();
    expect(backend.state.points.find((p) => p.id === 'P0002')).toMatchObject({ status: 'archived', negative_memory: false });
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
  });

  it('"never suggest again" sends the flag, also without a reason', async () => {
    const { user, backend } = renderApp(wsPath('/points'));
    const card = await screen.findByTestId('card-P0002');
    await user.click(within(card).getByRole('button', { name: /^Archive P0002/ }));
    await user.click(within(await screen.findByRole('dialog')).getByRole('button', { name: 'Archive, never suggest again' }));
    await waitFor(() => expect(archives(backend, 'P0002')).toEqual([{ revision: expect.any(Number), negative_memory: true }]));
    expect(await screen.findByText(/^P0002 archived\. It is not suggested again; the same idea in completely different words/)).toBeTruthy();
  });

  it('offers no block for a point that failed the check: it stays away anyway', async () => {
    const backend = createMockBackend();
    backend.state.config.locale.ui_locale = 'zh-CN';
    const { user } = renderApp(wsPath('/points'), { backend, locale: 'zh-CN' });
    const card = await screen.findByTestId('card-P0005');
    await user.click(within(card).getByRole('button', { name: /^归档 P0005/ }));
    const dialog = await screen.findByRole('dialog', { name: '归档 P0005？' });
    expect(within(dialog).getByText('这个研究点没有通过 Orange 的检查，本来就不会再被提出。')).toBeTruthy();
    expect(within(dialog).queryByRole('button', { name: '归档，不再提出' })).toBeNull();
    await user.click(within(dialog).getByRole('button', { name: '归档' }));
    // the message follows the answer, not the button
    expect(await screen.findByText('P0005 已归档。以后不再提出；完全换一种说法的同一想法仍可能出现。')).toBeTruthy();
  });

  it('keeps the sentence when the point changed elsewhere, and archives the new version', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/points'), { backend });
    const card = await screen.findByTestId('card-P0002');
    const point = backend.state.points.find((p) => p.id === 'P0002')!;
    await user.click(within(card).getByRole('button', { name: /^Archive P0002/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Archive P0002?' });
    await waitFor(() => expect(requestsTo(backend, 'GET', /\/points\/P0002$/)).toHaveLength(1));
    point.revision += 1; // the CLI was faster
    const revision = point.revision;
    await user.type(within(dialog).getByLabelText(/^Why/), 'too small a step');
    await user.click(within(dialog).getByRole('button', { name: 'Archive' }));
    expect((await within(dialog).findByRole('alert')).textContent).toMatch(/Your sentence is still here/);
    expect((within(dialog).getByLabelText(/^Why/) as HTMLInputElement).value).toBe('too small a step');
    await waitFor(async () => {
      await user.click(within(dialog).getByRole('button', { name: 'Archive' }));
      expect(archives(backend, 'P0002').at(-1)).toEqual({ revision, reason: 'too small a step' });
    });
    await waitFor(() => expect(point.status).toBe('archived'));
  });

  it('keeps the dialog and the sentence when the card moves to another column or out of the list', async () => {
    for (const path of ['/points', '/points?view=list&status=candidate']) {
      const { user, backend, unmount } = renderApp(wsPath(path));
      const shown = await screen.findByTestId(path === '/points' ? 'card-P0002' : 'row-P0002');
      await waitFor(() => expect(backend.sources.size).toBe(1));
      await user.click(within(shown).getByRole('button', { name: /^Archive P0002/ }));
      const dialog = await screen.findByRole('dialog', { name: 'Archive P0002?' });
      const reason = within(dialog).getByLabelText(/^Why/) as HTMLInputElement;
      await user.type(reason, 'too small');
      // an exploration picks the point
      const point = backend.state.points.find((p) => p.id === 'P0002')!;
      expect(point.status).toBe('candidate');
      point.status = 'queued';
      point.revision += 1;
      backend.emit('point.transitioned', 'P0002', { from: 'candidate', to: 'queued', action: 'enqueue' }, { kind: 'system', id: 'explore' });
      if (path === '/points') await waitFor(() => expect(within(screen.getByTestId('column-queued')).getByTestId('card-P0002')).toBeTruthy());
      else await waitFor(() => expect(screen.queryByTestId('row-P0002')).toBeNull());
      expect(screen.getByRole('dialog', { name: 'Archive P0002?' })).toBe(dialog);
      expect(reason.value).toBe('too small');
      // the new version is what gets archived, at the first try
      const { revision } = point;
      await user.type(reason, ' a step{Enter}');
      await waitFor(() => expect(archives(backend, 'P0002')).toEqual([{ revision, reason: 'too small a step' }]));
      await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
      expect(point.status).toBe('archived');
      unmount();
    }
  });

  it('says so when the point was archived elsewhere while the dialog was open', async () => {
    const { user, backend } = renderApp(wsPath('/points'));
    await user.click(within(await screen.findByTestId('card-P0002')).getByRole('button', { name: /^Archive P0002/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Archive P0002?' });
    const point = backend.state.points.find((p) => p.id === 'P0002')!;
    point.status = 'archived';
    point.revision += 1;
    backend.emit('point.archived', 'P0002', { action: 'archive', from: 'candidate' }, { kind: 'user', id: 'cli' });
    await waitFor(() => expect(screen.queryByTestId('card-P0002')).toBeNull());
    await user.click(within(dialog).getByRole('button', { name: 'Archive' }));
    expect((await within(dialog).findByRole('alert')).textContent).toMatch(/^This point is already archived\. Change its reason/);
  });

  it('shows and changes the reason and the block of an archived point without restoring it', async () => {
    const { user, backend } = renderApp(wsPath('/points/P0008'));
    const note = await screen.findByTestId('archived-note');
    expect(note.textContent).toContain('Archive reason: none given');
    await user.click(within(note).getByRole('button', { name: 'Edit the archive reason of P0008' }));
    const dialog = await screen.findByRole('dialog', { name: 'Archive reason of P0008' });
    const save = within(dialog).getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(save.disabled).toBe(true);
    await user.type(within(dialog).getByLabelText(/^Why is it archived\?/), 'selected, but too costly');
    await user.click(save);
    // shown as typed, although "selected" is also a code
    await waitFor(() => expect(screen.getByTestId('archived-note').textContent).toContain('Archive reason: selected, but too costly'));
    await user.click(within(screen.getByTestId('archived-note')).getByRole('button', { name: 'Never suggest again' }));
    await waitFor(() => expect(screen.getByTestId('archived-note').textContent).toContain('P0008 is not suggested again; the same idea in completely different words'));
    expect(within(screen.getByTestId('archived-note')).queryByRole('button', { name: 'Never suggest again' })).toBeNull();
    expect(archives(backend, 'P0008')).toEqual([
      { revision: expect.any(Number), reason: 'selected, but too costly' },
      { revision: expect.any(Number), negative_memory: true },
    ]);
    expect(requestsTo(backend, 'POST', /\/restore$/)).toHaveLength(0);
    // deleting it for good forgets the block
    await user.click(screen.getByRole('button', { name: /^Delete P0008 permanently/ }));
    expect((await screen.findByRole('dialog')).textContent).toMatch(/the project history keeps a record.*Orange no longer uses your rating or your reason, and may suggest the idea again/);
  });

  it('removes a reason, and keeps the sentence when the point changed elsewhere', async () => {
    const backend = createMockBackend();
    const point = backend.state.points.find((p) => p.id === 'P0008')!;
    Object.assign(point, { archive_reason: 'wrong window', archive_reason_typed: true, archived_by_user: true });
    const { user } = renderApp(wsPath('/points/P0008'), { backend });
    const note = await screen.findByTestId('archived-note');
    await user.click(within(note).getByRole('button', { name: 'Edit the archive reason of P0008' }));
    const dialog = await screen.findByRole('dialog', { name: 'Archive reason of P0008' });
    const field = within(dialog).getByRole('textbox') as HTMLTextAreaElement;
    const save = within(dialog).getByRole('button', { name: 'Save' }) as HTMLButtonElement;
    expect(field.value).toBe('wrong window');
    point.revision += 1; // the CLI was faster
    await user.clear(field);
    await user.type(field, 'too costly');
    await user.click(save);
    // no advice to refresh: that would lose the sentence, and the new version is loaded already
    const alert = await within(dialog).findByRole('alert');
    expect(alert.textContent).toBe('This research point was changed elsewhere in the meantime. Your sentence is still here: save again, or cancel and look at the new version.');
    expect(field.value).toBe('too costly');
    await waitFor(async () => {
      await user.click(save);
      expect(point.archive_reason).toBe('too costly');
    });
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());

    await user.click(within(screen.getByTestId('archived-note')).getByRole('button', { name: 'Edit the archive reason of P0008' }));
    const again = await screen.findByRole('dialog', { name: 'Archive reason of P0008' });
    await user.clear(within(again).getByRole('textbox'));
    await user.click(within(again).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.getByTestId('archived-note').textContent).toContain('Archive reason: none given'));
    expect(archives(backend, 'P0008').at(-1)).toEqual({ revision: expect.any(Number), reason: '' });
  });

  it('puts the codes of a point Orange archived into words, and lets the user keep reworded versions away too', async () => {
    const backend = createMockBackend();
    const point = backend.state.points.find((p) => p.id === 'P0008')!;
    Object.assign(point, { archive_reason: 'aged_out', negative_memory: true, archived_from: 'candidate' });
    point.history = [...point.history, { action: 'age_out', from: 'candidate', to: 'archived', actor: { kind: 'system', id: 'explore' }, reason: 'aged_out', ts: '2026-11-23T10:00:00Z' }];
    const { user } = renderApp(wsPath('/points/P0008'), { backend });
    const note = await screen.findByTestId('archived-note');
    expect(note.textContent).toContain('Archive reason: not selected for several rounds');
    // Orange's own block is the weaker one: no promise about reworded versions, and the button is there
    expect(note.textContent).toContain('P0008 does not come back in the same words, but a lightly reworded version can.');
    expect(note.textContent).not.toContain('is not suggested again');
    await user.click(within(note).getByRole('button', { name: 'Never suggest again' }));
    await waitFor(() => expect(screen.getByTestId('archived-note').textContent).toContain('P0008 is not suggested again; the same idea in completely different words'));
    expect(archives(backend, 'P0008')).toEqual([{ revision: expect.any(Number), negative_memory: true }]);
    const blocked = screen.getByTestId('archived-note');
    expect(within(blocked).queryByRole('button', { name: 'Never suggest again' })).toBeNull();
    // the reason is still Orange's: in words, and not offered for editing
    expect(blocked.textContent).toContain('Archive reason: not selected for several rounds');
    await user.click(within(blocked).getByRole('button', { name: /^Edit the archive reason/ }));
    expect((within(await screen.findByRole('dialog')).getByRole('textbox') as HTMLTextAreaElement).value).toBe('');
  });
});

describe('selecting a verified point (plan §5.2)', () => {
  it('asks to confirm the direction and the primary target, then sends both', async () => {
    const { user, backend } = renderApp(wsPath('/points'));
    const card = await screen.findByTestId('card-P0001');
    await user.click(within(card).getByRole('button', { name: /Select P0001/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Select P0001' });
    expect(await within(dialog).findByText(/Neural-operator surrogates for structural mechanics/)).toBeTruthy();
    const submit = within(dialog).getByRole('button', { name: 'Select point' });
    expect((submit as HTMLButtonElement).disabled).toBe(true);
    // defaults to the configured primary target
    expect(((await within(dialog).findByRole('radio', { name: /CCF-B/ })) as HTMLInputElement).checked).toBe(true);
    await user.click(within(dialog).getByRole('radio', { name: /CAS Q2/ }));
    await user.click(within(dialog).getByLabelText('This is still my research direction.'));
    await user.click(submit);

    await waitFor(() => expect(within(screen.getByTestId('column-selected')).getByText(/Physics-consistent neural operator/)).toBeTruthy());
    const [req] = requestsTo(backend, 'POST', /\/points\/P0001\/select$/);
    expect(req?.body).toEqual({ revision: 5, direction_confirmed: true, primary_venue: 'cas-q2' });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('explains a refused selection with the core reason', async () => {
    const backend = createMockBackend();
    backend.failNext('POST', /\/points\/P0001\/select$/, 409, 'point.invalid_transition', 'x', { reason: 'primary_venue_missing' });
    const { user } = renderApp(wsPath('/points'), { backend });
    const card = await screen.findByTestId('card-P0001');
    await user.click(within(card).getByRole('button', { name: /Select P0001/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Select P0001' });
    await within(dialog).findByRole('radio', { name: /CCF-B/ });
    await user.click(within(dialog).getByLabelText('This is still my research direction.'));
    await user.click(within(dialog).getByRole('button', { name: 'Select point' }));
    const alert = await within(screen.getByTestId('card-P0001')).findByRole('alert');
    expect(alert.textContent).toMatch(/Choose the primary target venue when selecting a point\./);
  });
});

describe('adding a research point (plan §5.2.1)', () => {
  it('posts the one-sentence idea and opens the new point', async () => {
    const { user, backend, router } = renderApp(wsPath('/points'));
    await screen.findByTestId('card-P0001');
    await user.click(screen.getByRole('button', { name: '+ Add research point' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add a research point' });
    await user.type(within(dialog).getByLabelText('Your idea'), 'Neural operators for rolling-contact fatigue in rails');
    await user.type(within(dialog).getByLabelText('Related papers (optional)'), '10.1016/j.jcp.2018.10.045, arXiv:2010.08895');
    await user.click(within(dialog).getByRole('button', { name: 'Add' }));
    await waitFor(() => expect(router.state.location.pathname).toBe(wsPath('/points/P0014')));
    const [req] = requestsTo(backend, 'POST', /\/points$/);
    expect(req?.body).toEqual({
      idea: 'Neural operators for rolling-contact fatigue in rails',
      papers: ['10.1016/j.jcp.2018.10.045', 'arXiv:2010.08895'],
      draft: true,
    });
    expect(await screen.findByRole('heading', { level: 1, name: /rolling-contact fatigue/ })).toBeTruthy();
  });
});
