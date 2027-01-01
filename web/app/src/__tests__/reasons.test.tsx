/** What the explorers are told about the user's opinions: the start window, the chat's approval card, the
 * settings, the archive dialogs and the point page. */
import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

type Backend = ReturnType<typeof createMockBackend>;

/** A backend where the user archived P0008 (and P0009) with a reason. */
function withReasons(also: string[] = [], reason = 'Too small'): Backend {
  const backend = createMockBackend();
  backend.state.jobs = backend.state.jobs.filter((j) => j.id !== 'J0003'); // no exploration is running
  for (const id of ['P0008', ...also]) {
    const point = backend.state.points.find((p) => p.id === id)!;
    Object.assign(point, { status: 'archived', archive_reason: reason, archive_reason_typed: true, archived_by_user: true });
  }
  return backend;
}

const LINE = '- P0008 "Operator learning for creep in nickel superalloys" | archived by the researcher | why: "Too small"';
const started = (backend: Backend) => requestsTo(backend, 'POST', /\/jobs$/).map((r) => (r.body as { params: Record<string, unknown> }).params.use_my_reasons);

async function openStart(backend: Backend, path = '/explore') {
  const app = renderApp(wsPath(path), { backend });
  await app.user.click((await screen.findAllByRole('button', { name: 'Start exploration' }))[0]!);
  const dialog = await screen.findByRole('dialog', { name: 'Start an exploration window' });
  await waitFor(() => expect((within(dialog).getByRole('button', { name: 'Start' }) as HTMLButtonElement).disabled).toBe(false));
  return { ...app, dialog };
}

describe('start window: what the explorers are told', () => {
  it('says it, shows the text word for word, and sends the reasons', async () => {
    const backend = withReasons();
    const { user, dialog } = await openStart(backend);
    expect(dialog.textContent).toContain('Orange tells the explorers what you think of 1 research point.');
    expect(dialog.textContent).not.toContain(LINE);
    const show = within(dialog).getByRole('button', { name: 'Show the text' });
    expect(show.getAttribute('aria-expanded')).toBe('false');
    await user.click(show);
    expect(await within(dialog).findByText(LINE)).toBeTruthy();
    expect(dialog.textContent).toContain('This exact text goes to the model of the role “explorer”');
    // its own form for editing must never sit in the form that starts the exploration
    expect(document.querySelector('#start-explore [data-testid="passed-on-text"]')).toBeNull();
    await user.click(within(dialog).getByRole('button', { name: 'Start' }));
    await waitFor(() => expect(started(backend)).toEqual([true]));
  });

  it('sends nothing for "not this time", for one time only', async () => {
    const backend = withReasons();
    const { user, dialog } = await openStart(backend);
    await user.click(within(dialog).getByLabelText('Not this time'));
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));
    await user.click((await screen.findAllByRole('button', { name: 'Start exploration' }))[0]!);
    const again = await screen.findByRole('dialog', { name: 'Start an exploration window' });
    const box = (await within(again).findByLabelText('Not this time')) as HTMLInputElement;
    expect(box.checked).toBe(false);
    await user.click(box);
    await user.click(within(again).getByRole('button', { name: 'Start' }));
    await waitFor(() => expect(started(backend)).toEqual([undefined]));
  });

  it('is silent without a reason, and says when the project passes nothing on', async () => {
    const none = createMockBackend();
    none.state.jobs = none.state.jobs.filter((j) => j.id !== 'J0003');
    const first = await openStart(none);
    expect(within(first.dialog).queryByTestId('reasons-for-start')).toBeNull();
    first.unmount();

    const backend = withReasons();
    backend.state.config.explore!.use_my_reasons = false;
    const { user, dialog } = await openStart(backend);
    expect(within(dialog).getByTestId('reasons-for-start').textContent).toBe('Your reasons are not passed on in this project. Change');
    await user.click(within(dialog).getByRole('button', { name: 'Start' }));
    await waitFor(() => expect(started(backend)).toEqual([undefined]));
  });

  it('leads to the switch in the settings', async () => {
    const backend = withReasons();
    backend.state.config.explore!.use_my_reasons = false;
    const { user, dialog } = await openStart(backend);
    await user.click(within(dialog).getByRole('link', { name: 'Change' }));
    expect(((await screen.findByLabelText(/^Tell the explorers my reasons/)) as HTMLInputElement).checked).toBe(false);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('does not pass on what it could not show', async () => {
    const backend = withReasons();
    backend.failNext('GET', /\/judgement$/, 500, 'internal', 'broken');
    const { user, dialog } = await openStart(backend);
    expect(dialog.textContent).toContain('Orange could not load your reasons, so this exploration would get none of them.');
    await user.click(within(dialog).getByRole('button', { name: 'Start' }));
    await waitFor(() => expect(started(backend)).toEqual([undefined]));
  });

  it('asks whose the reasons of an imported project are, and takes another answer later', async () => {
    const backend = createMockBackend();
    backend.state.jobs = backend.state.jobs.filter((j) => j.id !== 'J0003');
    backend.state.imported = { reasons: 3, mine: null };
    const { user, dialog, unmount } = await openStart(backend);
    expect(dialog.textContent).toContain('This project was imported with 3 archive reasons. Orange does not use them until you say whose they are.');
    await user.click(within(dialog).getByRole('button', { name: 'They are mine' }));
    await waitFor(() => expect(backend.state.imported?.mine).toBe(true));
    await waitFor(() => expect(within(dialog).queryByRole('button', { name: 'They are mine' })).toBeNull());
    unmount();

    const settings = renderApp(wsPath('/settings'), { backend });
    await settings.user.click(await screen.findByText('What the explorers are told'));
    const text = await screen.findByTestId('passed-on-text');
    expect(text.textContent).toContain('3 archive reasons from before the import: you said they are yours.');
    await settings.user.click(within(text).getByRole('button', { name: "Someone else's" }));
    await waitFor(() => expect(text.textContent).toContain("you said they are someone else's, so they are not passed on."));
    expect(requestsTo(backend, 'POST', /\/judgement:claim$/).map((r) => r.body)).toEqual([{ mine: true }, { mine: false }]);
  });
});

describe('the text itself', () => {
  it('holds a line back and passes it on again; the window stays usable', async () => {
    const backend = withReasons(['P0009']);
    const { user, dialog } = await openStart(backend);
    await user.click(within(dialog).getByRole('button', { name: 'Show the text' }));
    // two points with the same reason share a line: held back together, edited on their pages
    const withhold = await within(dialog).findByRole('button', { name: 'Do not pass on what you wrote about P0009, P0008' });
    expect(within(dialog).queryByRole('button', { name: /^Edit the archive reason/ })).toBeNull();
    await user.click(withhold);
    const undo = await within(dialog).findByRole('button', { name: 'Pass on again what you wrote about P0009, P0008' });
    await waitFor(() => expect(document.activeElement).toBe(undo));
    expect(dialog.textContent).toContain('Not passed on. The sentence stays saved in the project.');
    expect(dialog.textContent).toContain('There is no reason of yours to pass on.');
    expect(within(dialog).queryByLabelText('Not this time')).toBeNull();
    await user.click(undo);
    await within(dialog).findByRole('button', { name: /^Do not pass on/ });
    expect(dialog.textContent).toContain('what you think of 2 research points.');
    expect(requestsTo(backend, 'POST', /\/judgement:withhold$/).map((r) => r.body)).toEqual([
      { ids: ['P0009', 'P0008'], withheld: true },
      { ids: ['P0009', 'P0008'], withheld: false },
    ]);
  });

  it('edits a sentence in place, and Escape closes only the field', async () => {
    const backend = withReasons();
    const point = backend.state.points.find((p) => p.id === 'P0008')!;
    const { user, dialog } = await openStart(backend);
    await user.click(within(dialog).getByRole('button', { name: 'Show the text' }));
    await user.click(await within(dialog).findByRole('button', { name: 'Edit the archive reason of P0008' }));
    let field = (await within(dialog).findByLabelText(/^Why is it archived/)) as HTMLTextAreaElement;
    expect(document.activeElement).toBe(field);
    await user.type(field, '{Escape}');
    expect(within(dialog).queryByLabelText(/^Why is it archived/)).toBeNull();
    expect(screen.getByRole('dialog', { name: 'Start an exploration window' })).toBeTruthy();

    await user.click(within(dialog).getByRole('button', { name: 'Edit the archive reason of P0008' }));
    field = (await within(dialog).findByLabelText(/^Why is it archived/)) as HTMLTextAreaElement;
    await user.clear(field);
    await user.type(field, 'Too costly');
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    expect(await within(dialog).findByText(LINE.replace('Too small', 'Too costly'))).toBeTruthy();
    expect(point.archive_reason).toBe('Too costly');
    expect(started(backend)).toEqual([]); // saving a sentence starts nothing
  });
});

describe('where a reason is typed', () => {
  const HINT = 'The next exploration gets this sentence as a hint. The window that starts it shows the exact text.';

  it.each([true, false])('says that it is passed on only while the project does so (%s)', async (on) => {
    const backend = withReasons();
    backend.state.config.explore!.use_my_reasons = on;
    const { user, unmount } = renderApp(wsPath('/points/P0002'), { backend });
    await user.click(await screen.findByRole('button', { name: /Archive P0002/ }));
    const dialog = await screen.findByRole('dialog', { name: 'Archive P0002?' });
    await waitFor(() => expect(requestsTo(backend, 'GET', /\/config$/).length).toBeGreaterThan(0));
    if (on) expect(await within(dialog).findByText(HINT)).toBeTruthy();
    expect(within(dialog).queryByText(HINT) !== null).toBe(on);
    unmount();
    const page = renderApp(wsPath('/points/P0008'), { backend });
    await page.user.click(await screen.findByRole('button', { name: 'Edit the archive reason of P0008' }));
    const edit = await screen.findByRole('dialog', { name: 'Archive reason of P0008' });
    if (on) expect(await within(edit).findByText(HINT)).toBeTruthy();
    expect(within(edit).queryByText(HINT) !== null).toBe(on);
  });

  it('a point page says that its reason is held back, and can undo it', async () => {
    const backend = withReasons();
    const point = backend.state.points.find((p) => p.id === 'P0008')!;
    point.note_withheld = true;
    const { user } = renderApp(wsPath('/points/P0008'), { backend });
    const note = await screen.findByTestId('archived-note');
    expect(note.textContent).toContain('The explorers are not told this reason.');
    await user.click(within(note).getByRole('button', { name: 'Pass on again what you wrote about P0008' }));
    await waitFor(() => expect(screen.getByTestId('archived-note').textContent).not.toContain('The explorers are not told'));
    expect(point.note_withheld).toBe(false);
  });
});

describe('settings: the switch', () => {
  it('saves it with the research settings and says what holds now', async () => {
    const backend = withReasons();
    const { user } = renderApp(wsPath('/settings'), { backend });
    const box = (await screen.findByLabelText(/^Tell the explorers my reasons/)) as HTMLInputElement;
    expect(box.checked).toBe(true);
    await user.click(screen.getByText('What the explorers are told'));
    const text = await screen.findByTestId('passed-on-text');
    expect(text.textContent).toContain(LINE);
    await user.click(box);
    await user.click(within(screen.getByTestId('research-settings')).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(backend.state.config.explore?.use_my_reasons).toBe(false));
    await waitFor(() => expect(text.textContent).toContain('Your reasons are not passed on in this project. When it is switched on, this is passed on:'));
    expect(text.textContent).not.toContain('This exact text goes to');
  });
});

describe('chat: the approval card of an exploration', () => {
  async function ask(backend: Backend) {
    const app = renderApp(wsPath('/chat'), { backend });
    await app.user.type(await screen.findByLabelText('Message'), 'Ask me before you explore{Enter}');
    const card = await screen.findByTestId('approval', {}, { timeout: 3000 });
    await waitFor(() => expect((within(card).getByRole('button', { name: 'Allow' }) as HTMLButtonElement).disabled).toBe(false));
    return { ...app, card };
  }
  const payload = (backend: Backend) => (requestsTo(backend, 'POST', /\/chat$/)[1]!.body as { resume: { payload: unknown }[] }).resume[0]!.payload;

  it('shows what is passed on and sends the answer with the approval', async () => {
    const backend = withReasons();
    const { user, card } = await ask(backend);
    expect(card.textContent).toContain('Orange tells the explorers what you think of 1 research point.');
    await user.click(within(card).getByRole('button', { name: 'Show the text' }));
    expect(await within(card).findByText(LINE)).toBeTruthy();
    await user.click(within(card).getByRole('button', { name: 'Allow' }));
    await waitFor(() => expect(payload(backend)).toEqual({ approved: true, editedArgs: { hours: 4, use_my_reasons: true } }));
  });

  it.each(['not this time', 'nothing to pass on'])('sends a no for "%s"', async (why) => {
    const backend = why === 'not this time' ? withReasons() : createMockBackend();
    const { user, card } = await ask(backend);
    if (why === 'not this time') await user.click(within(card).getByLabelText('Not this time'));
    else expect(within(card).queryByTestId('reasons-for-start')).toBeNull();
    await user.click(within(card).getByRole('button', { name: 'Allow' }));
    await waitFor(() => expect(payload(backend)).toEqual({ approved: true, editedArgs: { hours: 4, use_my_reasons: false } }));
  });
});
