/** What the explorers are told about the user's opinions: the start window, the chat's approval card, the
 * settings, the archive dialogs and the point page. */
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router';
import { describe, expect, it, vi } from 'vitest';
import { createClient } from '@orange/sdk';
import { AppProviders, createQueryClient } from '../AppProviders';
import { createMockBackend } from '../mocks/backend';
import { ApprovalCard } from '../pages/ChatPage';
import { aRating } from '../test/rating';
import { renderApp, requestsTo, WS_ID, wsPath } from '../test/renderApp';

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

const button = (within_: HTMLElement, name: string | RegExp) => within(within_).getByRole('button', { name }) as HTMLButtonElement;
const UNSAVED = 'You changed a reason and have not saved it yet. Save the change or cancel it, then go on.';

/** The answers to `GET …/judgement` wait until the returned function is called. */
function holdJudgement(backend: Backend): () => void {
  const answer = backend.fetch;
  let release = () => {};
  const gate = new Promise<void>((resolve) => (release = resolve));
  backend.fetch = async (input, init) => {
    if (/\/judgement$/.test(String(input))) await gate;
    return answer(input, init);
  };
  return release;
}

/** Unfold the text, open the reason of P0008 for editing and change it, without saving. */
async function changeReason(user: ReturnType<typeof renderApp>['user'], where: HTMLElement, text: string) {
  await user.click(button(where, 'Show the text'));
  await user.click(await within(where).findByRole('button', { name: 'Edit the archive reason of P0008' }));
  const field = (await within(where).findByLabelText(/^Why is it archived/)) as HTMLTextAreaElement;
  await user.clear(field);
  await user.type(field, text);
  return field;
}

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

  it('does not announce what "not this time" holds back', async () => {
    const backend = withReasons();
    const { user, dialog } = await openStart(backend);
    await user.click(button(dialog, 'Show the text'));
    await within(dialog).findByText(LINE);
    const promises = ['Orange tells the explorers what you think of', 'This exact text goes to', 'Passed on: the reasons you gave'];
    for (const text of promises) expect(dialog.textContent).toContain(text);
    await user.click(within(dialog).getByLabelText('Not this time'));
    expect(dialog.textContent).toContain('This exploration gets none of your reasons.');
    for (const text of promises) expect(dialog.textContent).not.toContain(text);
    expect(within(dialog).getByText(LINE)).toBeTruthy(); // can still be read
    await user.click(within(dialog).getByLabelText('Not this time'));
    for (const text of promises) expect(dialog.textContent).toContain(text);
    expect(dialog.textContent).not.toContain('This exploration gets none');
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

  it('can not be started before the line is there', async () => {
    const backend = withReasons();
    const release = holdJudgement(backend);
    const { user } = renderApp(wsPath('/explore'), { backend });
    await user.click((await screen.findAllByRole('button', { name: 'Start exploration' }))[0]!);
    const dialog = await screen.findByRole('dialog', { name: 'Start an exploration window' });
    expect(button(dialog, 'Start').disabled).toBe(true);
    release();
    await waitFor(() => expect(button(dialog, 'Start').disabled).toBe(false));
    expect(within(dialog).getByTestId('reasons-for-start')).toBeTruthy();
  });

  it('can not be started while a changed sentence is not saved', async () => {
    const backend = withReasons();
    const { user, dialog } = await openStart(backend);
    const field = await changeReason(user, dialog, 'My secret plan');
    expect(button(dialog, 'Start').disabled).toBe(true);
    expect(within(dialog).getByText(UNSAVED)).toBeTruthy();
    fireEvent.submit(document.getElementById('start-explore')!); // Enter in a field above
    // hiding the text neither drops the sentence nor lets the old one go
    await user.click(button(dialog, 'Hide the text'));
    expect(button(dialog, 'Start').disabled).toBe(true);
    await user.click(button(dialog, 'Show the text'));
    expect(within(dialog).getByLabelText(/^Why is it archived/)).toBe(field);
    expect(field.value).toBe('My secret plan');

    await user.clear(field);
    await user.type(field, 'Too small'); // as it was: nothing to save
    expect(button(dialog, 'Start').disabled).toBe(false);
    await user.type(field, ' a step');
    expect(button(dialog, 'Start').disabled).toBe(true);
    await user.click(button(within(dialog).getByTestId('passed-on-text'), 'Save'));
    await waitFor(() => expect(button(dialog, 'Start').disabled).toBe(false));
    expect(within(dialog).queryByText(UNSAVED)).toBeNull();
    expect(started(backend)).toEqual([]);
    await user.click(button(dialog, 'Start'));
    await waitFor(() => expect(started(backend)).toEqual([true]));
    expect(backend.state.points.find((p) => p.id === 'P0008')!.archive_reason).toBe('Too small a step');
  });

  it('can be started again after the change is cancelled, also with the whole window', async () => {
    const backend = withReasons();
    const { user, dialog } = await openStart(backend);
    await changeReason(user, dialog, 'Other');
    await user.click(button(within(dialog).getByTestId('passed-on-text'), 'Cancel'));
    expect(button(dialog, 'Start').disabled).toBe(false);
    await user.click(button(dialog, 'Edit the archive reason of P0008'));
    await user.type(await within(dialog).findByLabelText(/^Why is it archived/), ' other');
    expect(button(dialog, 'Start').disabled).toBe(true);
    await user.click(within(dialog).getAllByRole('button', { name: 'Cancel' }).at(-1)!);
    await user.click((await screen.findAllByRole('button', { name: 'Start exploration' }))[0]!);
    const again = await screen.findByRole('dialog', { name: 'Start an exploration window' });
    await waitFor(() => expect(button(again, 'Start').disabled).toBe(false));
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
    backend.state.imported = { ratings: 1, reasons: 3, mine: null };
    const { user, dialog, unmount } = await openStart(backend);
    expect(dialog.textContent).toContain('This project was imported with 1 rating and 3 archive reasons. Orange does not use them until you say whose they are.');
    await user.click(within(dialog).getByRole('button', { name: 'They are mine' }));
    await waitFor(() => expect(backend.state.imported?.mine).toBe(true));
    await waitFor(() => expect(within(dialog).queryByRole('button', { name: 'They are mine' })).toBeNull());
    expect(dialog.textContent).toContain('You said they are yours.');
    unmount();

    const settings = renderApp(wsPath('/settings'), { backend });
    await settings.user.click(await screen.findByText('What the explorers are told'));
    const text = await screen.findByTestId('passed-on-text');
    expect(text.textContent).toContain('From before the import: 1 rating and 3 archive reasons. You said they are yours.');
    await settings.user.click(within(text).getByRole('button', { name: "Someone else's" }));
    await waitFor(() => expect(text.textContent).toContain("You said they are someone else's, so Orange does not use them."));
    expect(requestsTo(backend, 'POST', /\/judgement:claim$/).map((r) => r.body)).toEqual([{ mine: true }, { mine: false }]);
  });

  it('keeps the answer about an import in the window, so that a wrong click can be undone', async () => {
    const backend = withReasons(); // also a sentence from after the import
    backend.state.imported = { ratings: 1, reasons: 3, mine: null };
    const { user, dialog, unmount } = await openStart(backend);
    await user.click(button(dialog, "Someone else's"));
    await waitFor(() => expect(dialog.textContent).toContain("You said they are someone else's, so Orange does not use them."));
    await waitFor(() => expect(document.activeElement).toBe(within(dialog).getByText(/^From before the import/)));
    await user.click(button(dialog, 'Show the text')); // said once: the text has the same line
    await within(dialog).findByText(LINE);
    expect(within(dialog).getAllByText(/^From before the import/)).toHaveLength(1);
    await user.click(button(dialog, 'Hide the text'));
    await user.click(button(dialog, 'They are mine'));
    await waitFor(() => expect(backend.state.imported?.mine).toBe(true));
    await waitFor(() => expect(dialog.textContent).toContain('You said they are yours.'));
    await user.click(button(dialog, "Someone else's"));
    await waitFor(() => expect(backend.state.imported?.mine).toBe(false));
    unmount();
    const again = await openStart(backend); // decided: the next start does not bring it up
    expect(again.dialog.textContent).toContain('what you think of 1 research point');
    expect(again.dialog.textContent).not.toContain('From before the import');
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
    expect(dialog.textContent).not.toContain('This exact text goes to'); // there is none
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

  it('changes the sentence of a rating in place, with the answer it belongs to', async () => {
    const backend = withReasons();
    const point = backend.state.points.find((p) => p.id === 'P0008')!;
    // the same reason was given for a rating: it stays when the archive reason is removed
    point.ratings = [aRating({ reason: 'Too small' })];
    const { user, dialog } = await openStart(backend);
    await user.click(within(dialog).getByRole('button', { name: 'Show the text' }));
    await user.click(await within(dialog).findByRole('button', { name: 'Edit the archive reason of P0008' }));
    await user.clear(await within(dialog).findByLabelText(/^Why is it archived/));
    await user.click(button(within(dialog).getByTestId('passed-on-text'), 'Save'));

    await user.click(await within(dialog).findByRole('button', { name: 'Change your rating of P0008' }));
    await within(dialog).findByTestId('rating-form');
    expect(document.activeElement).toBe(within(dialog).getByLabelText(/^Why\?/));
    await user.keyboard('{Escape}'); // at once: the window with its hours and budget stays
    expect(screen.getByRole('dialog', { name: 'Start an exploration window' })).toBe(dialog);
    expect(within(dialog).queryByTestId('rating-form')).toBeNull();
    expect(document.activeElement).toBe(button(dialog, 'Change your rating of P0008'));

    await user.keyboard('{Enter}');
    const form = await within(dialog).findByTestId('rating-form');
    expect((within(form).getByRole('radio', { name: 'Not worth it' }) as HTMLInputElement).checked).toBe(true);
    const field = within(form).getByLabelText(/^Why\?/) as HTMLTextAreaElement;
    expect(field.value).toBe('Too small');
    await user.type(field, ' for a paper');
    expect(within(dialog).getByText(UNSAVED)).toBeTruthy();
    expect(button(dialog, 'Start').disabled).toBe(true);
    fireEvent.keyDown(field, { key: 'Escape', isComposing: true }); // the input method takes it
    expect(field.value).toBe('Too small for a paper');
    await user.keyboard('{Escape}'); // closes the form, not the window; nothing is saved
    expect(within(dialog).queryByTestId('rating-form')).toBeNull();
    expect(button(dialog, 'Start').disabled).toBe(false);

    await user.click(within(dialog).getByRole('button', { name: 'Change your rating of P0008' }));
    await user.type(await within(dialog).findByLabelText(/^Why\?/), ' for a paper');
    await user.click(button(within(dialog).getByTestId('rating-form'), 'Save'));
    expect(await within(dialog).findByText(/\| why: "Too small for a paper"$/)).toBeTruthy();
    expect(document.activeElement).toBe(button(dialog, 'Change your rating of P0008'));
    const [sent] = requestsTo(backend, 'POST', /\/points\/P0008\/rating$/);
    expect(sent?.body).toEqual({ answer: 'not_worth', reason: 'Too small for a paper', digest: expect.any(String), seen_before: true });
    expect(point.archive_reason).toBeNull();
    expect(started(backend)).toEqual([]);
  });

  it('keeps an open edit when the text can not be read again', async () => {
    const backend = withReasons();
    const { user, dialog, queryClient } = await openStart(backend);
    const field = await changeReason(user, dialog, 'Other');
    backend.failNext('GET', /\/judgement$/, 500, 'internal', 'broken');
    backend.failNext('GET', /\/points\/P0008$/, 500, 'internal', 'broken');
    await queryClient.invalidateQueries({ queryKey: ['ws', WS_ID] });
    expect(await within(dialog).findByTestId('not-current-notice')).toBeTruthy();
    expect(within(dialog).getByLabelText(/^Why is it archived/)).toBe(field);
    expect(button(dialog, 'Start').disabled).toBe(true);
  });

  it('can not be changed in a read-only project', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    Object.assign(backend.state.points.find((p) => p.id === 'P0008')!, { status: 'archived', archive_reason: 'Too small', archive_reason_typed: true });
    backend.state.imported = { ratings: 0, reasons: 1, mine: true };
    const { user } = renderApp(wsPath('/settings'), { backend });
    await screen.findByTestId('read-only-banner');
    await user.click(await screen.findByText('What the explorers are told'));
    const text = await screen.findByTestId('passed-on-text');
    for (const name of ['Edit the archive reason of P0008', 'Do not pass on what you wrote about P0008', "Someone else's"]) {
      expect(button(text, name).disabled, name).toBe(true);
    }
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
    backend.state.ratings.heldBack.set('P0008', ['Too small']);
    const { user } = renderApp(wsPath('/points/P0008'), { backend });
    const note = await screen.findByTestId('archived-note');
    expect(note.textContent).toContain('The explorers are not told this reason.');
    await user.click(within(note).getByRole('button', { name: 'Pass on again what you wrote about P0008' }));
    await waitFor(() => expect(screen.getByTestId('archived-note').textContent).not.toContain('The explorers are not told'));
    expect(backend.state.ratings.heldBack.has('P0008')).toBe(false);
  });
});

describe('a point page without an archive reason', () => {
  const TOLD = 'The explorers are told what you wrote when you rated it: “Too small — Smith 2024”.';

  it.each([
    ['the project passes reasons on', true],
    ['the switch is off', false],
  ])('says that the words of the rating still go out (%s)', async (_, on) => {
    const backend = withReasons();
    backend.state.config.explore!.use_my_reasons = on;
    backend.state.points.find((p) => p.id === 'P0008')!.ratings = [aRating({ reason: 'Too small', known_work: 'Smith 2024' })];
    const { user } = renderApp(wsPath('/points/P0008'), { backend });
    const note = () => screen.findByTestId('archived-note');
    await user.click(within(await note()).getByRole('button', { name: 'Edit the archive reason of P0008' }));
    expect((await note()).textContent).not.toContain(TOLD);
    const dialog = await screen.findByRole('dialog', { name: 'Archive reason of P0008' });
    await user.clear(within(dialog).getByRole('textbox'));
    await user.click(button(dialog, 'Save'));
    expect(await screen.findByText('Archive reason of P0008 removed.')).toBeTruthy();
    await waitFor(async () => expect((await note()).textContent).toContain('Archive reason: none given'));
    await waitFor(() => expect(requestsTo(backend, 'GET', /\/judgement$/).length).toBeGreaterThan(0));
    if (on) await waitFor(async () => expect((await note()).textContent).toContain(TOLD));
    expect((await note()).textContent!.includes(TOLD)).toBe(on);
  });

  it('still shows the words of the rating, and passes them on again when they are held back', async () => {
    const backend = withReasons();
    const point = backend.state.points.find((p) => p.id === 'P0008')!;
    point.ratings = [aRating({ reason: 'Too small', known_work: 'Smith 2024' })];
    backend.state.ratings.heldBack.set('P0008', ['Too small']);
    const { user } = renderApp(wsPath('/points/P0008'), { backend });
    const note = await screen.findByTestId('archived-note');
    const mine = screen.getByTestId('my-rating');
    expect(mine.textContent).toContain('Why: Too small');
    expect(mine.textContent).toContain('Named as existing work, not checked by Orange: Smith 2024');
    // said once, at the newest sentence
    expect(screen.getAllByText('The explorers are not told this reason.')).toHaveLength(1);
    expect(note.textContent).toContain('The explorers are not told this reason.');
    await user.click(within(note).getByRole('button', { name: 'Edit the archive reason of P0008' }));
    const dialog = await screen.findByRole('dialog', { name: 'Archive reason of P0008' });
    await user.clear(within(dialog).getByRole('textbox'));
    await user.click(button(dialog, 'Save'));
    await waitFor(() => expect(screen.getByTestId('archived-note').textContent).toContain('Archive reason: none given'));
    await waitFor(() => expect(screen.getByTestId('my-rating').textContent).toContain('The explorers are not told this reason.'));
    expect(screen.getByTestId('archived-note').textContent).not.toContain('The explorers are not told');
    await user.click(button(screen.getByTestId('my-rating'), 'Pass on again what you wrote about P0008'));
    await waitFor(() => expect(screen.queryByText('The explorers are not told this reason.')).toBeNull());
  });
});

describe('a point page with an archive reason and another one of a rating', () => {
  const ONLY = 'Only your newest reason can be passed on to the explorers; this one is not.';
  const HELD = 'The explorers are not told this reason.';
  const page = (newest: 'rating' | 'archive', held: boolean) => {
    const backend = withReasons(); // P0008: archived with "Too small"
    const point = backend.state.points.find((p) => p.id === 'P0008')!;
    point.ratings = [aRating({ reason: 'Done before' })];
    backend.state.ratings.archived.set('P0008', newest === 'rating' ? point.ratings[0]!.seq - 1 : point.ratings[0]!.seq + 1);
    if (held) backend.state.ratings.heldBack.set('P0008', [newest === 'rating' ? 'Done before' : point.archive_reason!]);
    return { ...renderApp(wsPath('/points/P0008'), { backend }), backend };
  };

  it.each(['rating', 'archive'] as const)('says it at the newest one that it is not passed on (%s)', async (newest) => {
    const { user, backend } = page(newest, true);
    const archived = await screen.findByTestId('archived-note');
    const rated = screen.getByTestId('my-rating');
    const [now, old] = newest === 'rating' ? [rated, archived] : [archived, rated];
    expect(within(now).getByText(HELD)).toBeTruthy();
    expect(within(old).queryByText(HELD)).toBeNull();
    expect(within(old).getByText(ONLY)).toBeTruthy();
    expect(within(now).queryByText(ONLY)).toBeNull();
    await user.click(within(now).getByRole('button', { name: 'Pass on again what you wrote about P0008' }));
    await waitFor(() => expect(screen.queryByText(HELD)).toBeNull());
    expect(backend.state.ratings.heldBack.has('P0008')).toBe(false);
  });

  it.each(['rating', 'archive'] as const)('says which one the explorers are told (%s)', async (newest) => {
    page(newest, false);
    const archived = await screen.findByTestId('archived-note');
    const told = newest === 'rating' ? 'The explorers are told what you wrote when you rated it: “Done before”.' : 'The explorers are told this reason.';
    await waitFor(() => expect(archived.textContent).toContain(told));
    expect(screen.getAllByText(ONLY)).toHaveLength(1);
    expect(within(newest === 'rating' ? archived : screen.getByTestId('my-rating')).getByText(ONLY)).toBeTruthy();
  });

  it('does not say that the named work stays here, for it goes with the newest reason', async () => {
    const { backend, unmount } = page('archive', false);
    unmount();
    backend.state.points.find((p) => p.id === 'P0008')!.ratings![0]!.known_work = 'Smith 2024';
    renderApp(wsPath('/points/P0008'), { backend });
    const rated = await screen.findByTestId('my-rating');
    expect(within(rated).getByText(`${ONLY} The existing work you named can go with the newest reason.`)).toBeTruthy();
    expect(within(rated).queryByText(ONLY)).toBeNull();
  });

  it('says nothing twice when both are the same sentence', async () => {
    const { backend, unmount } = page('archive', false);
    unmount();
    backend.state.points.find((p) => p.id === 'P0008')!.ratings![0]!.reason = backend.state.points.find((p) => p.id === 'P0008')!.archive_reason!;
    renderApp(wsPath('/points/P0008'), { backend });
    await screen.findByTestId('my-rating');
    expect(screen.queryByText(ONLY)).toBeNull();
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

  it('shows what was saved also without the live connection', async () => {
    const backend = withReasons();
    const { user } = renderApp(wsPath('/settings'), { backend });
    const box = await screen.findByLabelText(/^Tell the explorers my reasons/);
    await user.click(screen.getByText('What the explorers are told'));
    const text = await screen.findByTestId('passed-on-text');
    for (const source of [...backend.sources]) source.close();
    await user.click(box);
    await user.click(button(screen.getByTestId('research-settings'), 'Save'));
    await waitFor(() => expect(text.textContent).toContain('Your reasons are not passed on in this project.'));
  });

  it('follows a change made elsewhere, and saving something else does not undo it', async () => {
    const backend = withReasons();
    const { user } = renderApp(wsPath('/settings'), { backend });
    const box = (await screen.findByLabelText(/^Tell the explorers my reasons/)) as HTMLInputElement;
    const form = screen.getByTestId('research-settings');
    await user.click(box);
    await user.click(box); // taken back: no change
    expect(button(form, 'Save').disabled).toBe(true);
    await user.click(within(form).getByRole('radio', { name: /Strict/ }));
    backend.state.config.explore!.use_my_reasons = false;
    backend.emit('config.changed', null, { changed: ['explore'], source: 'api' });
    await waitFor(() => expect(box.checked).toBe(false));
    expect((within(form).getByRole('radio', { name: /Strict/ }) as HTMLInputElement).checked).toBe(true);
    await user.click(button(form, 'Save'));
    await waitFor(() => expect(backend.state.config.points?.ask_policy).toBe('strict'));
    expect(requestsTo(backend, 'PATCH', /\/config$/).map((r) => r.body)).toEqual([{ points: { ask_policy: 'strict' } }]);
    expect(backend.state.config.explore?.use_my_reasons).toBe(false);
    await waitFor(() => expect(button(form, 'Save').disabled).toBe(true));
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

  it('can not be allowed before the line is there', async () => {
    const backend = withReasons();
    const release = holdJudgement(backend);
    const { user } = renderApp(wsPath('/chat'), { backend });
    await user.type(await screen.findByLabelText('Message'), 'Ask me before you explore{Enter}');
    const card = await screen.findByTestId('approval', {}, { timeout: 3000 });
    await waitFor(() => expect(button(card, "Don't allow").disabled).toBe(false));
    expect(button(card, 'Allow').disabled).toBe(true);
    release();
    await waitFor(() => expect(button(card, 'Allow').disabled).toBe(false));
    expect(within(card).getByTestId('reasons-for-start')).toBeTruthy();
  });

  it('can be refused but not allowed while a changed sentence is not saved', async () => {
    const { user, card } = await ask(withReasons());
    await changeReason(user, card, 'My secret plan');
    expect(within(card).getByText(UNSAVED)).toBeTruthy();
    expect([button(card, 'Allow').disabled, button(card, "Don't allow").disabled]).toEqual([true, false]);
    await user.click(button(card, 'Cancel'));
    expect(button(card, 'Allow').disabled).toBe(false);
  });

  it('sends what the card says when the last of several requests is answered', async () => {
    const backend = withReasons();
    const onSubmit = vi.fn();
    const interrupts = ['start_exploration', 'archive_point'].map((name) => ({ id: `int-${name}`, reason: 'tool_call', message: name, toolCallId: name }));
    const calls = new Map(interrupts.map((i) => [i.toolCallId, { id: i.toolCallId, name: i.message, args: '{}', state: 'pending' as const }]));
    render(
      <AppProviders services={{ client: createClient({ fetch: backend.fetch }), eventSource: backend.eventSource }} queryClient={createQueryClient()} initialLocale="en">
        <MemoryRouter>
          <ApprovalCard ws={WS_ID} interrupts={interrupts} calls={calls} onSubmit={onSubmit} />
        </MemoryRouter>
      </AppProviders>,
    );
    const card = await screen.findByTestId('approval');
    const user = userEvent.setup();
    const both = (name: string) => within(card).getAllByRole('button', { name }) as HTMLButtonElement[];
    await waitFor(() => expect(both('Allow')[0]!.disabled).toBe(false));
    await user.click(both('Allow')[0]!); // the exploration
    await changeReason(user, card, 'My secret plan');
    // the other answer would send the exploration off with the old sentence
    expect([both('Allow')[1]!.disabled, both("Don't allow")[1]!.disabled, both("Don't allow")[0]!.disabled]).toEqual([true, true, false]);
    await user.click(button(card, 'Cancel'));
    await user.click(within(card).getByLabelText('Not this time'));
    await user.click(both("Don't allow")[1]!);
    expect(onSubmit.mock.calls).toEqual([[{ 'int-start_exploration': { editedArgs: { use_my_reasons: false } }, 'int-archive_point': false }]]);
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
