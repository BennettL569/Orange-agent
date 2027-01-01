/** Blind rating: the page, the marks of scores already seen, the line on the exploration, the point page. */
import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import type { JudgementTable } from '@orange/sdk';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { createMockBackend } from '../mocks/backend';
import { aRating } from '../test/rating';
import { renderApp, requestsTo, WS_ID, wsPath } from '../test/renderApp';

type Backend = ReturnType<typeof createMockBackend>;
type User = ReturnType<typeof renderApp>['user'];

const RATE = wsPath('/points/rate');
const P2 = 'Graph neural surrogate for topology optimisation with manufacturability constraints';
const P5 = 'Fourier neural operator for 2D linear elasticity';
const point = (backend: Backend, id: string) => backend.state.points.find((p) => p.id === id)!;
const card = () => screen.findByTestId('rate-card');
const radio = (name: string) => screen.getByRole('radio', { name }) as HTMLInputElement;
const button = (name: string | RegExp) => screen.getByRole('button', { name }) as HTMLButtonElement;
const reason = () => screen.getByLabelText(/^Why\?/) as HTMLTextAreaElement;
const box = () => screen.getByLabelText("I have already seen Orange's view of this point") as HTMLInputElement;
const SAVE = "Save and show Orange's view";
const sent = (backend: Backend) => requestsTo(backend, 'POST', /\/rating$/).map((r) => r.body as Record<string, unknown>);

async function rate(user: User, answer = 'Not worth it') {
  await user.click(radio(answer));
  await user.click(button(SAVE));
  return screen.findByTestId('rate-outcome');
}

describe('the blind page', () => {
  it('shows what a colleague would see, and asks for nothing else, until the answer is saved', async () => {
    const backend = createMockBackend();
    point(backend, 'P0002').closest_work = [
      { key: 'arxiv:2010.08895', title: 'A close work', year: 2021, venue: 'ICLR', url: null, verified: true, differences: { problem: 'CRITIC SAYS', method: null, data: null, finding: null } },
      { key: 'title:x', title: 'A bad address', year: null, venue: null, url: 'javascript:alert(1)', verified: true, differences: {} },
    ];
    const { user } = renderApp(RATE, { backend });
    const shown = await card();
    expect(within(shown).getByRole('heading', { level: 2 }).textContent).toBe(P2);
    expect(within(shown).getByTestId('rate-progress').textContent).toBe('1 of 2');
    expect(within(shown).getByText(/reaches 95% of SIMP compliance/)).toBeTruthy();
    expect(within(shown).getByRole('link', { name: 'A close work' }).getAttribute('href')).toBe('https://arxiv.org/abs/2010.08895');
    expect(within(shown).getByText('A bad address').closest('a')).toBeNull();
    expect(button(SAVE).disabled).toBe(true); // no answer yet
    for (const hint of ['P0002', '51', 'Doable', 'CRITIC SAYS', 'early screening']) expect(document.body.textContent, hint).not.toContain(hint);
    expect(requestsTo(backend, 'GET', /\/points/)).toEqual([]);

    await user.click(radio('Not worth it'));
    expect(document.activeElement).toBe(reason());
    await user.type(reason(), 'Only another surrogate');
    await user.type(screen.getByLabelText(/^Has someone done it already/), 'Smith 2024');
    expect(requestsTo(backend, 'GET', /\/points/)).toEqual([]);
    await user.click(button(SAVE));

    const outcome = await screen.findByTestId('rate-outcome');
    expect(sent(backend)).toEqual([{ answer: 'not_worth', reason: 'Only another surrogate', known_work: 'Smith 2024', digest: expect.any(String), ticket: expect.any(String), seen_before: false }]);
    expect(point(backend, 'P0002').ratings?.at(-1)?.not_blind).toBeNull();
    const view = within(outcome).getByRole('heading', { name: "Orange's view" }).parentElement!;
    expect(view.textContent).toContain('Doable, with clear gaps');
    expect(await within(view).findByText('51 of 100 for CCF-B')).toBeTruthy();
    expect(view.textContent).toContain('early screening only');
    expect(view.textContent).toMatch(/judges/i); // Orange's reason in words
    expect(outcome.textContent).toContain('Why: Only another surrogate');
    expect(outcome.textContent).toContain('Named as existing work, not checked by Orange: Smith 2024');
    expect(outcome.textContent).toContain('Orange will not verify it by itself, unless you pin it.');
    expect(within(outcome).getByRole('link', { name: 'Open P0002' }).getAttribute('href')).toBe(wsPath('/points/P0002'));
    expect(within(outcome).getByText("Saved. Your answer next to Orange's view:")).toBe(document.activeElement);
    expect(within(shown).getByRole('heading', { level: 2 }).textContent).toBe(P2); // the card stays

    await user.click(button('Next'));
    await waitFor(() => expect(screen.getByRole('heading', { level: 2, name: P5 })).toBe(document.activeElement));
    expect(screen.getByTestId('rate-progress').textContent).toBe('2 of 2');
    expect(reason().value).toBe('');
  });

  it('archives with the reason just given in one click', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(RATE, { backend });
    await card();
    await user.click(radio('Not worth it'));
    await user.click(button('Too incremental'));
    expect(reason().value).toBe('Too incremental');
    await user.click(button(SAVE));
    await user.click(await screen.findByRole('button', { name: 'Archive with this reason, never suggest again' }));
    expect(await screen.findByText(/^P0002 archived\. It is not suggested again;/)).toBeTruthy();
    expect(requestsTo(backend, 'POST', /\/P0002\/archive$/).map((r) => r.body)).toEqual([{ revision: 2, reason: 'Too incremental', negative_memory: true }]);
    expect(document.activeElement).toBe(button('Next'));
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it.each([
    ['Not worth it', 'Archive with this reason, never suggest again'],
    ['Worth a week', 'Pin: verify it first'],
  ])('"%s": leads to the page when the research point was changed meanwhile', async (answer, action) => {
    const backend = createMockBackend();
    const { user } = renderApp(RATE, { backend });
    await card();
    await user.click(radio(answer));
    await user.type(reason(), 'My reason');
    await user.click(button(SAVE));
    await screen.findByTestId('rate-outcome');
    point(backend, 'P0002').revision += 1;
    await user.click(button(action));
    expect((await screen.findByRole('alert')).textContent).toBe('P0002 was changed in the meantime, so nothing was done. Open it to see what is new; you can archive or pin it there.');
    expect(screen.queryByRole('button', { name: action })).toBeNull(); // it could only fail again
    const link = screen.getByRole('link', { name: 'Open P0002' });
    expect(document.activeElement).toBe(link);
    await user.click(link);
    await user.click(await screen.findByRole('button', { name: /^Archive P0002/ }));
    const field = within(await screen.findByRole('dialog', { name: 'Archive P0002?' })).getByLabelText(/^Why\?/) as HTMLInputElement;
    expect(field.value).toBe(answer === 'Not worth it' ? 'My reason' : ''); // praise is no reason for archiving
  });

  it('offers to pin what is worth a week, and nothing for "cannot tell"', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(RATE, { backend });
    await card();
    const outcome = await rate(user, 'Worth a week');
    expect(outcome.textContent).toContain('Orange will not archive it for not being picked several rounds in a row.');
    await user.click(button('Pin: verify it first'));
    expect(await screen.findByText('P0002 pinned.')).toBeTruthy();
    await user.click(button('Next'));
    await screen.findByRole('heading', { level: 2, name: P5 });
    const second = await rate(user, 'Cannot tell');
    expect(within(second).getAllByRole('button').map((b) => b.textContent)).toEqual(['Next']);
  });

  it('names the venue of the reason too, which may be another one than that of the score', async () => {
    const backend = createMockBackend();
    Object.assign(point(backend, 'P0002'), { conclusion: { value: 'recommend', reason_key: 'points.reason.meets_target', next_step_key: '', args: { target: 'ccf-a' } } });
    const { user } = renderApp(RATE, { backend });
    await card();
    const outcome = await rate(user);
    await waitFor(() => expect(outcome.textContent).toContain('for CCF-B'));
    expect(outcome.textContent).toContain('CCF-A');
    expect(outcome.textContent).not.toContain('ccf-');
  });

  it('shows the worst defect of the check, and the closest work when the reason is the novelty', async () => {
    const backend = createMockBackend();
    Object.assign(point(backend, 'P0002'), {
      status: 'inconclusive',
      conclusion: { value: 'not_recommended', reason_key: 'points.reason.novelty_low', next_step_key: '', args: {} },
      reasoning_check: { defects: [{ state: 'todo', statement: 'A SMALL GAP', done: false }, { state: 'fatal', statement: 'THE PROOF FAILS', done: false }] },
      closest_work: [{ key: 'arxiv:2010.08895', title: 'A close work', year: 2021, venue: 'ICLR', url: null, verified: true, differences: {} }],
    });
    const { user } = renderApp(RATE, { backend });
    await card();
    expect(document.body.textContent).not.toContain('THE PROOF FAILS');
    const outcome = await rate(user, 'Worth a week');
    expect(outcome.textContent).toContain('Fatal flaw found by the reasoning check: THE PROOF FAILS');
    expect(outcome.textContent).not.toContain('A SMALL GAP');
    expect(outcome.textContent).toContain('Closest existing work: A close work');
    expect(within(outcome).getByRole('link', { name: 'A close work' })).toBeTruthy();
    // the two rules of the exploration concern candidates only
    expect(outcome.textContent).not.toContain('Orange will not archive it');
    expect(screen.queryByRole('button', { name: 'Pin: verify it first' })).toBeNull();
  });

  it.each([
    ['todo', 'Still to fix, from the reasoning check: No control.'],
    ['undecided', 'Possibly fatal, the reasoning check could not settle it: No control.'],
  ])('says how bad a defect of a recommended research point is (%s)', async (state, text) => {
    const backend = createMockBackend();
    Object.assign(point(backend, 'P0002'), { reasoning_check: { defects: [{ state, statement: 'No control.', done: false }] } });
    const { user } = renderApp(RATE, { backend });
    await card();
    expect((await rate(user)).textContent).toContain(text);
  });

  it('says it when no close work was found', async () => {
    const backend = createMockBackend();
    point(backend, 'P0002').closest_work = [];
    renderApp(RATE, { backend });
    expect((await card()).textContent).toContain('Orange found no close work. That does not prove there is none.');
  });

  it('says it when no target is chosen', async () => {
    const backend = createMockBackend();
    backend.state.config.venues!.targets = [];
    const { user } = renderApp(RATE, { backend });
    await card();
    expect((await rate(user)).textContent).toContain('51 of 100, no target chosen');
  });

  it('saves with Ctrl+Enter only: a stray Enter would show the scores too early', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(RATE, { backend });
    await card();
    await user.click(radio('Cannot tell'));
    await user.type(screen.getByLabelText(/^Has someone done it already/), 'Smith{Enter}');
    await user.click(radio('Cannot tell'));
    radio('Cannot tell').focus();
    await user.keyboard('{Enter}');
    fireEvent.keyDown(reason(), { key: 'Enter', ctrlKey: true, isComposing: true }); // the input method takes it
    await user.click(box()); // none of them has saved it: the answer is still open
    expect(sent(backend)).toEqual([]);
    await user.keyboard('{Control>}{Enter}{/Control}');
    await screen.findByTestId('rate-outcome');
    expect(sent(backend)).toEqual([expect.objectContaining({ answer: 'unsure', seen_before: true })]);
  });

  it('keeps the focus on the answers while they are chosen with the keyboard', async () => {
    const { user } = renderApp(RATE);
    await card();
    radio('Worth a week').focus();
    await user.keyboard(' ');
    expect(radio('Worth a week').checked).toBe(true);
    expect(document.activeElement).toBe(radio('Worth a week'));
  });

  it('fills the reason with a button, and keeps what was typed', async () => {
    const { user } = renderApp(RATE);
    await card();
    expect(screen.queryByRole('button', { name: 'Already done' })).toBeNull();
    await user.click(radio('Not worth it'));
    await user.click(button('Too incremental'));
    await user.click(button('Already done'));
    expect(reason().value).toBe('Already done');
    await user.click(radio('Worth a week')); // a button's text belongs to "not worth it"
    expect(reason().value).toBe('');
    await user.type(reason(), 'Cheap');
    await user.click(radio('Not worth it'));
    expect(reason().value).toBe('Cheap');
    await user.click(button('Not my direction'));
    expect(reason().value).toBe('Cheap, Not my direction');
  });

  it('says what happens to the reason in this project', async () => {
    const backend = createMockBackend();
    const on = renderApp(RATE, { backend });
    await card();
    expect(await screen.findByText('Without a reason the answer is saved, but the explorers do not learn why.')).toBeTruthy();
    expect(screen.getByText(/^The next exploration gets this sentence as a hint/)).toBeTruthy();
    expect(screen.getByText('Orange does not check this. The next exploration gets it as a hint too.')).toBeTruthy();
    on.unmount();
    backend.state.config.explore!.use_my_reasons = false;
    renderApp(RATE, { backend });
    await within(await card()).findByText('Your reasons are not passed on in this project.');
    expect(screen.queryByText(/^Without a reason/)).toBeNull();
    expect(screen.getByText('Orange does not check this.')).toBeTruthy();
  });

  it('works in Chinese', async () => {
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const { user } = renderApp(RATE, { locale: 'zh-CN' });
    const shown = await card();
    expect(screen.getByRole('heading', { level: 1 }).textContent).toBe('盲评研究点');
    expect(shown.textContent).toContain('第 1 个，共 2 个');
    expect(shown.textContent).toContain('这个研究点值得你花一周时间吗？');
    await user.click(radio('不值得'));
    await user.click(button('增量太小'));
    await user.click(button('保存并显示 Orange 的看法'));
    const outcome = await screen.findByTestId('rate-outcome');
    await waitFor(() => expect(outcome.textContent).toMatch(/对 .+：51 分（满分 100）/));
    expect(outcome.textContent).toContain('只做过初筛');
    expect(button('按这个理由归档，不再提出')).toBeTruthy();
  });

  it('skips one for good, and the rest at once; says before how to go on later instead', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(RATE, { backend });
    const shown = await card();
    const hint = within(shown).getByText('A skipped research point is not offered for blind rating again. To go on later, just close the page: the rest stays until an exploration brings new research points.');
    for (const name of ['Skip', 'Skip the rest']) expect(button(name).getAttribute('aria-describedby')).toBe(hint.id);
    await user.click(button('Skip'));
    await screen.findByRole('heading', { level: 2, name: P5 });
    await user.click(button('Skip the rest'));
    const done = await screen.findByTestId('nothing-waits');
    expect(done.textContent).toBe('That was the set of J0006. A new one comes with the next exploration that brings new research points.');
    expect(document.activeElement).toBe(done);
    expect(requestsTo(backend, 'POST', /\/ratings:skip$/).map((r) => r.body)).toEqual([{ pid: 'P0002' }, { rest: true, job_id: 'J0006' }]);
    expect((screen.getByTestId('my-ratings') as HTMLDetailsElement).open).toBe(true); // nothing is hidden now
  });

  it('says so when no research point waits', async () => {
    const backend = createMockBackend();
    backend.state.ratings.set = { job_id: null, ids: [] };
    renderApp(RATE, { backend });
    expect((await screen.findByTestId('nothing-waits')).textContent).toBe('No research point is waiting. A new set comes with the next exploration that brings new research points.');
    expect(screen.getByTestId('my-ratings').textContent).toContain('You have not rated a research point yet.');
    expect(screen.queryByTestId('comparison')).toBeNull();
  });

  it('does not speak of a finished set when nothing of it was rated', async () => {
    const backend = createMockBackend();
    backend.state.ratings.set = { job_id: 'J0006', ids: [] }; // Orange archived all of them
    renderApp(RATE, { backend });
    expect((await screen.findByTestId('nothing-waits')).textContent).toBe('No research point is waiting. A new set comes with the next exploration that brings new research points.');
  });
});

describe('the blind page when something changes', () => {
  const scrolled = vi.fn();
  /** jsdom has no scrollIntoView; the one of Chrome returns a promise. */
  const withScrolling = () => {
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled(this.getAttribute('role'), document.activeElement?.textContent);
      return Promise.resolve();
    };
  };
  afterEach(() => {
    Reflect.deleteProperty(Element.prototype, 'scrollIntoView');
    scrolled.mockClear();
  });

  it('keeps the sentence and asks again when the text was changed', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(RATE, { backend });
    await card();
    await user.click(radio('Not worth it'));
    await user.type(reason(), 'Too close to FNO');
    point(backend, 'P0002').hypothesis = 'A REVISED HYPOTHESIS';
    await user.click(button(SAVE));
    expect((await screen.findByRole('alert')).textContent).toBe('The research point was changed while you were reading. Read the new text; your sentence is kept.');
    expect(screen.getByText('A REVISED HYPOTHESIS')).toBeTruthy();
    expect(reason().value).toBe('Too close to FNO');
    expect(radio('Not worth it').checked).toBe(false); // it was about the old text
    await rate(user);
    expect(sent(backend)[1]).toMatchObject({ reason: 'Too close to FNO' });
    expect(point(backend, 'P0002').ratings?.[0]?.not_blind).toBeNull();
  });

  it.each(['deleted', 'edited by the user'])('goes on with the next one when the research point was %s', async (how) => {
    const backend = createMockBackend();
    const { user } = renderApp(RATE, { backend });
    await card();
    await user.click(radio('Not worth it'));
    await user.type(reason(), 'Too close to FNO');
    if (how === 'deleted') backend.state.points = backend.state.points.filter((p) => p.id !== 'P0002');
    else {
      point(backend, 'P0002').hypothesis = 'My own hypothesis';
      backend.state.ratings.touched.add('P0002');
    }
    withScrolling();
    await user.click(button(SAVE));
    await screen.findByRole('heading', { level: 2, name: P5 });
    const notice = screen.getByRole('alert');
    await waitFor(() => expect(scrolled).toHaveBeenLastCalledWith('alert', P5)); // after the focus went to the next card
    expect(notice.textContent).toContain(how === 'deleted' ? `“${P2}” was deleted elsewhere.` : `“${P2}” was changed elsewhere and is no longer in this set.`);
    expect(notice.textContent).toContain('Your answer was not saved.');
    expect(within(notice).getByText('Too close to FNO')).toBeTruthy();
    expect(reason().value).toBe('');
    const link = within(notice).queryByRole('link', { name: 'Open P0002' });
    if (how === 'deleted') expect(link).toBeNull();
    else expect([link!.getAttribute('href'), link!.getAttribute('target')]).toEqual([wsPath('/points/P0002'), '_blank']); // the words stay here
    await rate(user); // the notice is still there next to the answer, and goes with the next card
    expect(within(screen.getByRole('alert')).getByText('Too close to FNO')).toBeTruthy();
    await user.click(button('Next'));
    await waitFor(() => expect(screen.queryByText('Too close to FNO')).toBeNull());
    expect(screen.getByTestId('nothing-waits')).toBeTruthy(); // the page itself is still there
  });

  it('shows the words about a second research point that leaves the set, and lets the user go to another page', async () => {
    withScrolling();
    const backend = createMockBackend();
    const { user } = renderApp(RATE, { backend });
    for (const [id, title, words] of [['P0002', P2, 'Too close to FNO'], ['P0005', P5, 'Only 2D']] as const) {
      await screen.findByRole('heading', { level: 2, name: title });
      await user.click(radio('Not worth it'));
      await user.type(reason(), words);
      backend.state.points = backend.state.points.filter((p) => p.id !== id);
      await user.click(button(SAVE));
      await waitFor(() => expect(within(screen.getByRole('alert')).getByText(words)).toBeTruthy());
    }
    expect(screen.getByTestId('nothing-waits')).toBeTruthy();
    await user.click(screen.getByRole('link', { name: /^Inbox/ }));
    expect(await screen.findByRole('heading', { level: 1, name: 'Inbox' })).toBeTruthy();
  });

  it('goes on after the notice that the text was changed', async () => {
    withScrolling();
    const backend = createMockBackend();
    const { user } = renderApp(RATE, { backend });
    await card();
    await user.click(radio('Not worth it'));
    point(backend, 'P0002').hypothesis = 'A REVISED HYPOTHESIS';
    await user.click(button(SAVE));
    await screen.findByText('A REVISED HYPOTHESIS');
    await user.click(button('Skip'));
    await screen.findByRole('heading', { level: 2, name: P5 });
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('loses nothing when the connection fails, and can be sent again', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(RATE, { backend });
    await card();
    await user.click(radio('Worth a week'));
    await user.type(reason(), 'Cheap');
    backend.failNext('POST', /\/rating$/, 500, 'internal', 'broken');
    await user.click(button(SAVE));
    expect(await screen.findByRole('alert')).toBeTruthy();
    expect(radio('Worth a week').checked).toBe(true);
    expect(reason().value).toBe('Cheap');
    await user.click(button(SAVE));
    expect(await screen.findByTestId('rate-outcome')).toBeTruthy();
  });

  it.each(['Skip', 'Skip the rest'])('says so when "%s" fails, and keeps the card', async (name) => {
    const backend = createMockBackend();
    const { user } = renderApp(RATE, { backend });
    await card();
    backend.failNext('POST', /\/ratings:skip$/, 500, 'internal', 'broken');
    await user.click(button(name));
    expect(within(await card()).getByRole('alert')).toBeTruthy();
    expect(screen.getByRole('heading', { level: 2, name: P2 })).toBeTruthy();
    await user.click(button('Skip'));
    await screen.findByRole('heading', { level: 2, name: P5 });
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('says so when the next card can not be loaded, and tries again', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(RATE, { backend });
    await card();
    await rate(user);
    backend.failNext('GET', /\/ratings\/next$/, 500, 'internal', 'broken');
    await user.click(button('Next'));
    const notice = await screen.findByTestId('not-current-notice');
    expect(screen.getByTestId('rate-outcome')).toBeTruthy(); // the saved answer stays in view
    await user.click(within(notice).getByRole('button'));
    await screen.findByRole('heading', { level: 2, name: P5 });
    expect(screen.queryByTestId('not-current-notice')).toBeNull();
  });

  it('never changes the card while the user reads, whatever is loaded meanwhile', async () => {
    const backend = createMockBackend();
    const { user, queryClient } = renderApp(RATE, { backend });
    await card();
    await user.type(reason(), 'Half a sen');
    backend.state.ratings.set = { job_id: 'J0009', ids: ['P0005'] };
    const before = requestsTo(backend, 'GET', /\/ratings\/next$/).length;
    await queryClient.invalidateQueries({ queryKey: ['ws', WS_ID] });
    await waitFor(() => expect(requestsTo(backend, 'GET', /\/ratings\/next$/).length).toBe(before + 1));
    expect(screen.getByRole('heading', { level: 2, name: P2 })).toBeTruthy();
    expect(reason().value).toBe('Half a sen');
  });

  it('can only be read in a read-only project', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    const { user } = renderApp(RATE, { backend });
    await card();
    await screen.findByTestId('read-only-banner');
    await user.click(radio('Worth a week'));
    for (const name of [SAVE, 'Skip', 'Skip the rest']) {
      expect(button(name).disabled, name).toBe(true);
      expect(button(name).title, name).not.toBe('');
    }
  });
});

describe('scores that were shown', () => {
  const key = `orange.scores_seen.${WS_ID}`;
  const marked = () => Object.keys(JSON.parse(localStorage.getItem(key) ?? '{}') as object).sort();

  it.each([
    ['the board', '/points', 'card-P0002'],
    ['the list', '/points?view=list', 'row-P0002'],
    ['the page of the point', '/points/P0002', 'composite'],
  ])('%s ticks the box in advance; the user may untick it', async (_name, path, shown) => {
    const backend = createMockBackend();
    const first = renderApp(wsPath(path), { backend });
    await screen.findByTestId(shown);
    await waitFor(() => expect(marked()).toContain('P0002'));
    first.unmount();
    const { user } = renderApp(RATE, { backend });
    await card();
    expect(box().checked).toBe(true);
    expect(screen.getByText(/^Orange showed it with its score in a browser on .+\. Untick it if you did not notice\.$/)).toBeTruthy();
    await rate(user);
    expect(sent(backend)[0]?.seen_before).toBe(true);
    expect(point(backend, 'P0002').ratings?.[0]?.not_blind).toBe('seen');
  });

  it('marks only what shows a score or a conclusion', async () => {
    const backend = createMockBackend();
    point(backend, 'P0008').composite = 40;
    Object.assign(point(backend, 'P0003'), { composite: null, conclusion: { value: 'not_recommended', reason_key: 'points.reason.novelty_low', next_step_key: '', args: {} } });
    Object.assign(point(backend, 'P0010'), { composite: null, conclusion: { value: 'not_assessed', reason_key: 'points.reason.not_scored', next_step_key: '', args: {} } });
    renderApp(wsPath('/points'), { backend });
    await screen.findByTestId('card-P0010');
    await waitFor(() => expect(marked()).toContain('P0002'));
    expect(marked()).toContain('P0003'); // a conclusion is enough
    expect(marked()).not.toContain('P0010'); // not scored yet
    expect(marked()).not.toContain('P0008'); // archived: not on the board
  });

  it('an opened report marks every research point it names, a folded one none', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/explore/J0006'), { backend });
    await user.click(await screen.findByRole('button', { name: 'Show report' }));
    await screen.findByText(/51 of 100/);
    await waitFor(() => expect(marked()).toEqual(['P0002', 'P0005']));
  });

  it('its own answer page does too: after a rollback the research point is offered again', async () => {
    const backend = createMockBackend();
    const first = renderApp(RATE, { backend });
    await card();
    expect(marked()).toEqual([]);
    await rate(first.user);
    expect(marked()).toEqual(['P0002']);
    first.unmount();
    Object.assign(point(backend, 'P0002'), { ratings: [] }); // the rollback
    backend.state.ratings.touched.clear();
    renderApp(RATE, { backend });
    expect(within(await card()).getByRole('heading', { level: 2 }).textContent).toBe(P2);
    expect(box().checked).toBe(true);
  });

  it('"My ratings" marks what it shows, once it is open', async () => {
    const backend = createMockBackend();
    point(backend, 'P0001').ratings = [aRating()]; // in the terminal, for example
    point(backend, 'P0006').ratings = [aRating({ orange: { composite: null, conclusion: 'not_assessed' } })];
    const { user } = renderApp(RATE, { backend });
    await card();
    await screen.findByTestId('my-rating-P0001');
    expect(marked()).toEqual([]);
    await user.click(screen.getByText('My ratings'));
    await waitFor(() => expect(marked()).toEqual(['P0001']));
  });

  it('nothing is ticked without a mark or with a blocked storage; a mark keeps its first date', async () => {
    const blocked = vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    const first = renderApp(RATE);
    await card();
    expect(box().checked).toBe(false);
    expect(screen.queryByText(/^Orange showed it/)).toBeNull();
    blocked.mockRestore();
    first.unmount();
    localStorage.setItem(key, JSON.stringify({ P0002: '2026-11-26T12:00:00Z' }));
    renderApp(wsPath('/points'));
    await waitFor(() => expect(marked()).toContain('P0005'));
    expect(JSON.parse(localStorage.getItem(key)!)).toMatchObject({ P0002: '2026-11-26T12:00:00Z' });
  });

  it('the server keeps them: a restart gives it another port, and the browser an empty storage', async () => {
    const backend = createMockBackend();
    const first = renderApp(wsPath('/points'), { backend });
    await waitFor(() => expect(backend.state.ratings.seen.has('P0002')).toBe(true));
    backend.state.ratings.seen.set('P0002', '2026-11-26T12:00:00Z');
    first.unmount();
    localStorage.clear();
    const { user } = renderApp(RATE, { backend });
    await card();
    expect(box().checked).toBe(true);
    expect(screen.getByText(/^Orange showed it with its score in a browser on Nov 26, 2026\./)).toBeTruthy();
    await rate(user);
    expect(sent(backend)[0]?.seen_before).toBe(true);
  });

  it('are told once per page, and again after a failure', async () => {
    const backend = createMockBackend();
    const calls = () => requestsTo(backend, 'POST', /\/ratings:seen$/).map((r) => (r.body as { ids: string[] }).ids);
    backend.failNext('POST', /\/ratings:seen$/, 500, 'internal');
    const { user } = renderApp(wsPath('/points'), { backend });
    await waitFor(() => expect(calls()).toHaveLength(1));
    expect(backend.state.ratings.seen.size).toBe(0);
    await user.click(screen.getByRole('button', { name: 'List' }));
    await waitFor(() => expect(backend.state.ratings.seen.has('P0002')).toBe(true));
    await user.click(screen.getByRole('button', { name: 'Board' }));
    await screen.findByTestId('card-P0002');
    expect(calls()).toHaveLength(2);
  });

  it.each([
    ['No', false, null],
    ['Yes, its score or conclusion', true, 'seen'],
  ])('a point older than the record: the user has to say it (%s)', async (said, seen_before, not_blind) => {
    const backend = createMockBackend();
    backend.state.ratings.olderThanRecord.add('P0002');
    const { user } = renderApp(RATE, { backend });
    await card();
    expect(screen.queryByRole('checkbox')).toBeNull();
    await user.click(radio('Not worth it'));
    expect(button(SAVE).disabled).toBe(true);
    await user.click(within(screen.getByRole('group', { name: "Have you already seen Orange's view of this point?" })).getByRole('radio', { name: said }));
    await user.click(button(SAVE));
    await screen.findByTestId('rate-outcome');
    expect(sent(backend)).toEqual([expect.objectContaining({ seen_before })]);
    expect(point(backend, 'P0002').ratings?.[0]?.not_blind).toBe(not_blind);
  });

  it('follows another tab, but not against the word of the user', async () => {
    const { user } = renderApp(RATE);
    await card();
    const openedElsewhere = () => {
      localStorage.setItem(key, JSON.stringify({ P0002: '2026-11-26T12:00:00Z' }));
      fireEvent(window, new StorageEvent('storage', { key }));
    };
    openedElsewhere();
    expect(box().checked).toBe(true);
    await user.click(box());
    expect(box().checked).toBe(false);
    openedElsewhere();
    expect(box().checked).toBe(false);
  });
});

describe('the way in from an exploration and from the board', () => {
  it('stands on the latest finished exploration while its set is open', async () => {
    const backend = createMockBackend();
    const first = renderApp(wsPath('/explore/J0006'), { backend });
    const line = await screen.findByTestId('rate-first');
    expect(line.textContent).toContain("Rate 2 of the new research points before you look at Orange's view.");
    await first.user.click(within(line).getByRole('link', { name: 'Rate blind' }));
    await card();
    await first.user.click(button('Skip'));
    await screen.findByRole('heading', { level: 2, name: P5 });
    first.unmount();
    const second = renderApp(wsPath('/explore/J0006'), { backend });
    expect((await screen.findByTestId('rate-first')).textContent).toContain('Rate 1 of the new research points');
    await second.user.click(screen.getByRole('link', { name: 'Rate blind' }));
    await card();
    await second.user.click(button('Skip the rest'));
    await screen.findByTestId('nothing-waits');
    second.unmount();
    renderApp(wsPath('/explore/J0006'), { backend });
    await screen.findByRole('button', { name: 'Show report' });
    await waitFor(() => expect(requestsTo(backend, 'GET', /\/ratings\/next$/).length).toBeGreaterThan(1));
    expect(screen.queryByTestId('rate-first')).toBeNull();
  });

  it.each(['J0003', 'J0002'])('not on a running exploration or another job (%s), and not on an older exploration', async (jid) => {
    const backend = createMockBackend();
    const first = renderApp(wsPath(`/explore/${jid}`), { backend });
    await screen.findByTestId(`job-${jid}`);
    expect(requestsTo(backend, 'GET', /\/ratings\/next$/)).toEqual([]);
    first.unmount();
    backend.state.ratings.set.job_id = 'J0009';
    renderApp(wsPath('/explore/J0006'), { backend });
    await screen.findByTestId('job-J0006');
    await waitFor(() => expect(requestsTo(backend, 'GET', /\/ratings\/next$/)).toHaveLength(1));
    expect(screen.queryByTestId('rate-first')).toBeNull();
  });

  it('a plain link in the header of the research points', async () => {
    renderApp(wsPath('/points'));
    expect((await screen.findByRole('link', { name: 'My ratings' })).getAttribute('href')).toBe(RATE);
  });
});

describe('my ratings and the comparison', () => {
  const FIRST_COUNTS = 'For each research point only the first blind answer counts; changing it later does not affect this table.';
  const fold = async (id: string) => (await screen.findByTestId(id)) as HTMLDetailsElement;

  it('are folded while a card is open, and list one line per research point', async () => {
    const backend = createMockBackend();
    point(backend, 'P0001').ratings = [aRating({ seq: 3, answer: 'worth', reason: 'Cheap', known_work: 'Smith 2024', not_blind: 'seen' })];
    point(backend, 'P0006').ratings = [aRating({ seq: 1, answer: 'worth' }), aRating({ seq: 2, answer: 'unsure' })];
    renderApp(RATE, { backend });
    await card();
    const mine = await fold('my-ratings');
    expect([mine.open, (await fold('comparison')).open, (await fold('reasons')).open]).toEqual([false, false, false]);
    const rows = within(mine).getAllByTestId(/^my-rating-/);
    expect(rows.map((r) => r.dataset.testid)).toEqual(['my-rating-P0001', 'my-rating-P0006']);
    for (const text of ['Worth a week', 'Nov 20, 2026', 'score seen before', 'the text was changed since', 'Why: Cheap', 'not checked by Orange: Smith 2024', 'Recommended']) {
      expect(rows[0]!.textContent, text).toContain(text);
    }
    expect(rows[1]!.textContent).toMatch(/^P0006 .*Cannot tell/);
    expect(rows[1]!.textContent).toContain('blind');
    expect(mine.textContent).toContain('Your ratings are saved in the project. Whoever gets the project can read them.');
  });

  it('change an answer in a dialog: the earlier words come back only with the same answer', async () => {
    const backend = createMockBackend();
    point(backend, 'P0001').ratings = [aRating({ answer: 'worth', reason: 'Cheap', known_work: 'Smith 2024' })];
    const { user } = renderApp(RATE, { backend });
    await card();
    const list = screen.getByTestId('my-ratings');
    await user.click(within(list).getByText('My ratings'));
    await user.click(within(list).getByRole('button', { name: 'Change your rating of P0001' }));
    const dialog = await screen.findByRole('dialog', { name: 'Your rating of P0001' });
    const field = (await within(dialog).findByLabelText(/^Why\?/)) as HTMLTextAreaElement;
    const work = within(dialog).getByLabelText(/^Has someone done it already/) as HTMLInputElement;
    expect(within(dialog).getByText(/^Here you see the scores, so this answer is not counted in the table\./)).toBeTruthy();
    expect(dialog.textContent).toContain('the text was changed since');
    expect([field.value, work.value]).toEqual(['Cheap', 'Smith 2024']);
    await user.click(within(dialog).getByRole('radio', { name: 'Cannot tell' }));
    expect([field.value, work.value]).toEqual(['', '']);
    await user.click(within(dialog).getByRole('radio', { name: 'Worth a week' }));
    expect([field.value, work.value]).toEqual(['Cheap', 'Smith 2024']);
    await user.click(within(dialog).getByRole('radio', { name: 'Not worth it' }));
    await user.click(within(dialog).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(sent(backend)).toEqual([{ answer: 'not_worth', digest: expect.any(String), seen_before: true }]);
    await waitFor(() => expect(screen.getByTestId('my-rating-P0001').textContent).toContain('not rated blind'));
    // the list shows the new answer, the table keeps the first one: said where the user would look for the change
    expect(screen.getByTestId('comparison').textContent).toContain(FIRST_COUNTS);
    await user.click(within(list).getByRole('button', { name: 'Change your rating of P0001' }));
    expect(await screen.findByText(/^Here you see the scores.* The table keeps your first blind answer\.$/)).toBeTruthy();
  });

  it('do not speak of a blind answer when there is none', async () => {
    const backend = createMockBackend();
    point(backend, 'P0001').ratings = [aRating({ answer: 'worth', not_blind: 'seen' })];
    const { user } = renderApp(RATE, { backend });
    await card();
    await user.click(screen.getByText('My ratings'));
    await user.click(button('Change your rating of P0001'));
    expect((await screen.findByText(/^Here you see the scores/)).textContent!.trim()).toBe('Here you see the scores, so this answer is not counted in the table.');
    expect(screen.getByTestId('comparison').textContent).not.toContain(FIRST_COUNTS);
  });

  it('open the dialog with the focus inside, also while the research point is still loading', async () => {
    const backend = createMockBackend();
    point(backend, 'P0001').ratings = [aRating({ answer: 'worth' })];
    const answer = backend.fetch;
    let release = () => {};
    const held = new Promise<void>((resolve) => (release = resolve));
    backend.fetch = async (input, init) => {
      if (/\/points\/P0001$/.test(String(input))) await held;
      return answer(input, init);
    };
    const { user } = renderApp(RATE, { backend });
    await card();
    await user.click(screen.getByText('My ratings'));
    const change = button('Change your rating of P0001');
    await user.click(change);
    const dialog = await screen.findByRole('dialog', { name: 'Your rating of P0001' });
    await user.tab();
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(dialog); // nothing to reach yet, and nothing behind it
    release();
    await within(dialog).findByTestId('rating-form');
    const first = within(dialog).getByRole('link', { name: 'Open P0001' });
    expect(document.activeElement).toBe(first);
    await user.tab({ shift: true });
    expect(document.activeElement).toBe(within(dialog).getByRole('button', { name: 'Save' }));
    await user.tab();
    expect(document.activeElement).toBe(first);
    await user.keyboard('{Escape}');
    expect(document.activeElement).toBe(change);
  });

  it('show the newest ten first', async () => {
    const backend = createMockBackend();
    const [template] = backend.state.points;
    for (let i = 0; i < 12; i += 1) backend.state.points.push({ ...template!, id: `P02${String(i).padStart(2, '0')}`, ratings: [aRating({ seq: i })] });
    const { user } = renderApp(RATE, { backend });
    await card();
    await user.click(screen.getByText('My ratings'));
    expect(screen.getAllByTestId(/^my-rating-/)).toHaveLength(10);
    await user.click(button('Show all 12'));
    expect(screen.getAllByTestId(/^my-rating-/)).toHaveLength(12);
  });

  /** The page with this table in place of the computed one. */
  async function comparison(table: JudgementTable): Promise<HTMLDetailsElement> {
    const backend = createMockBackend();
    point(backend, 'P0001').ratings = [aRating()];
    const answer = backend.fetch;
    backend.fetch = async (input, init) => {
      const response = await answer(input, init);
      return /\/judgement$/.test(String(input)) ? Response.json({ ...((await response.json()) as object), table }) : response;
    };
    renderApp(RATE, { backend });
    return fold('comparison');
  }
  const NONE = { not_blind: 0, older_rubric: 0, other_target: 0 };
  const FEW = 'With fewer than 30 this says nothing reliable about how well you agree.';

  it('counts the answers per conclusion, checked research points first', async () => {
    const shown = await comparison({
      target: 'ccf-b',
      n: 8,
      rows: [
        { checked: true, conclusion: 'recommend', worth: 2, not_worth: 1, unsure: 0 },
        { checked: true, conclusion: 'not_recommended', worth: 1, not_worth: 2, unsure: 0 },
        { checked: false, conclusion: 'recommend', worth: 1, not_worth: 1, unsure: 0 },
      ],
      excluded: { not_blind: 3, older_rubric: 1, other_target: 2 },
    });
    await waitFor(() => expect(within(shown).getByRole('heading', { level: 2 }).textContent).toBe("Your answers and Orange's conclusions for CCF-B"));
    expect(shown.textContent).toContain('Orange judges how well it suits CCF-B. A difference does not mean that either is wrong.');
    const rows = Array.from(shown.querySelectorAll('tr'), (row) => Array.from(row.children, (cell) => cell.textContent));
    expect(rows).toEqual([
      ['', 'Worth a week', 'Not worth it', 'Cannot tell'],
      ['Checked'],
      ['Recommended', '2', '1', '0'],
      ['Not recommended', '1', '2', '0'],
      ['Early screening only'],
      ['Recommended', '1', '1', '0'],
    ]);
    expect(shown.textContent).toContain('Not in the table: 3 not blind, 2 for another target, 1 under an older scoring rubric.');
    expect(shown.textContent).not.toMatch(/%|correlat|chance/i);
  });

  it.each([
    [0, '0 blind ratings so far.', true],
    [1, '1 blind rating so far.', true],
    [29, '29 blind ratings so far.', true],
    [30, '30 blind ratings so far.', false],
  ])('with %i blind ratings says how much that is', async (n, text, few) => {
    const shown = await comparison({ target: 'ccf-b', n, rows: n ? [{ checked: false, conclusion: 'recommend', worth: n, not_worth: 0, unsure: 0 }] : [], excluded: NONE });
    expect(shown.textContent).toContain(text);
    expect(shown.textContent!.includes(FEW)).toBe(few);
    expect(shown.textContent!.includes(FIRST_COUNTS)).toBe(n > 0);
    expect(within(shown).queryByTestId('rating-table') !== null).toBe(n > 0);
    expect(shown.textContent).not.toContain('Not in the table');
  });

  it('without a target says what Orange judges by', async () => {
    const shown = await comparison({ target: null, n: 1, rows: [], excluded: NONE });
    expect(within(shown).getByRole('heading', { level: 2 }).textContent).toBe("Your answers and Orange's conclusions (no target chosen)");
    expect(shown.textContent).toContain('Orange judges it with its standard weights.');
  });

  it('asks whose the opinions of an imported project are', async () => {
    const backend = createMockBackend();
    backend.state.imported = { ratings: 2, reasons: 1, mine: null };
    const { user } = renderApp(RATE, { backend });
    expect(await screen.findByText(/^This project was imported with 2 ratings and 1 archive reason\./)).toBeTruthy();
    await user.click(button('They are mine'));
    await waitFor(() => expect(screen.queryByText(/^This project was imported with/)).toBeNull());
    expect(screen.getByTestId('reasons').textContent).toContain('You said they are yours.');
  });
});

describe('the page of a research point', () => {
  const mine = () => screen.findByTestId('my-rating');
  const dialog = () => screen.findByRole('dialog', { name: 'Your rating of P0002' });

  it('asks the question, and takes the answer in place next to the scores', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/points/P0002'), { backend });
    expect((await mine()).textContent).toBe('Is this worth a week of your work?');
    await user.click(button('Rate this research point'));
    const form = await dialog();
    expect(screen.getByTestId('composite')).toBeTruthy(); // still in view
    expect(within(form).queryByRole('link')).toBeNull();
    expect((within(form).getByRole('button', { name: 'Save' }) as HTMLButtonElement).disabled).toBe(true);
    await user.click(within(form).getByRole('radio', { name: 'Not worth it' }));
    await user.keyboard('Too small{Control>}{Enter}{/Control}');
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(await screen.findByText('Your rating of P0002 is saved.')).toBeTruthy();
    expect(sent(backend)).toEqual([{ answer: 'not_worth', reason: 'Too small', digest: expect.any(String), seen_before: true }]); // no ticket
    expect(point(backend, 'P0002').ratings?.[0]?.not_blind).toBe('picked');
    await waitFor(async () => expect((await mine()).textContent).toContain('Why: Too small'));
    expect(document.activeElement).toBe(button('Change your rating of P0002')); // where the dialog was opened
    expect((await mine()).textContent).toContain('Orange will not verify it by itself, unless you pin it.');
    expect((await mine()).textContent).not.toContain('the text was changed since');
  });

  it('shows the earlier answers folded; a draft has no such section', async () => {
    const backend = createMockBackend();
    point(backend, 'P0002').ratings = [aRating({ seq: 1, reason: 'First' }), aRating({ seq: 2, answer: 'worth', reason: 'Second' })];
    const first = renderApp(wsPath('/points/P0002'), { backend });
    const section = await mine();
    expect(section.textContent).toContain('the text was changed since'); // both are about an older text
    const folded = within(section).getByText('1 earlier answer').closest('details')!;
    expect(folded.open).toBe(false);
    expect(folded.textContent).toContain('Why: First');
    expect(folded.textContent).not.toContain('Second');
    expect(section.textContent).toContain('Orange will not archive it for not being picked several rounds in a row.');
    first.unmount();
    point(backend, 'P0002').status = 'draft';
    renderApp(wsPath('/points/P0002'), { backend });
    await screen.findByRole('heading', { level: 1, name: P2 });
    expect(screen.queryByTestId('my-rating')).toBeNull();
  });

  it('keeps the sentence when the text was changed, and saves it about the new text', async () => {
    const backend = createMockBackend();
    const { user } = renderApp(wsPath('/points/P0002'), { backend });
    await mine();
    await user.click(button('Rate this research point'));
    const form = await dialog();
    await user.click(within(form).getByRole('radio', { name: 'Worth a week' }));
    await user.keyboard('Cheap');
    point(backend, 'P0002').hypothesis = 'A REVISED HYPOTHESIS';
    await user.click(within(form).getByRole('button', { name: 'Save' }));
    expect((await within(form).findByRole('alert')).textContent).toMatch(/Read the new text; your sentence is kept\.$/);
    await screen.findByText('A REVISED HYPOTHESIS');
    await user.click(within(form).getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(sent(backend)[1]).toMatchObject({ answer: 'worth', reason: 'Cheap' });
  });

  it('does not save an answer about a text that was replaced meanwhile', async () => {
    const backend = createMockBackend();
    const { user, queryClient } = renderApp(wsPath('/points/P0002'), { backend });
    await mine();
    await user.click(button('Rate this research point'));
    const form = await dialog();
    await user.click(within(form).getByRole('radio', { name: 'Worth a week' }));
    point(backend, 'P0002').hypothesis = 'A REVISED HYPOTHESIS';
    await queryClient.invalidateQueries({ queryKey: ['ws', WS_ID, 'points'] });
    await screen.findByText('A REVISED HYPOTHESIS'); // on the page, behind the dialog
    await user.click(within(form).getByRole('button', { name: 'Save' }));
    expect((await within(form).findByRole('alert')).textContent).toMatch(/Read the new text; your sentence is kept\.$/);
    expect(point(backend, 'P0002').ratings ?? []).toEqual([]);
  });

  it.each([
    ['the same words', 'Too small', 'What you wrote about P0002 is not passed on to the explorers.'],
    ['new words', 'Done by others', 'What you wrote now about P0002 is passed on to the explorers; what you held back before still is not.'],
  ])('says whether %s are passed on after the user held some back', async (_name, text, said) => {
    const backend = createMockBackend();
    point(backend, 'P0002').ratings = [aRating({ reason: 'Too small' })];
    backend.state.ratings.heldBack.set('P0002', ['Too small']);
    const { user } = renderApp(wsPath('/points/P0002'), { backend });
    expect((await mine()).textContent).toContain('The explorers are not told this reason.');
    await user.click(button('Change your rating of P0002'));
    const form = await dialog();
    const field = await within(form).findByLabelText(/^Why\?/);
    await user.clear(field);
    await user.type(field, text);
    await user.click(within(form).getByRole('button', { name: 'Save' }));
    expect(await screen.findByText(said)).toBeTruthy();
  });

  it('keeps the focus inside the dialog and gives it back', async () => {
    const backend = createMockBackend();
    point(backend, 'P0002').ratings = [aRating({ answer: 'not_worth' })];
    const { user } = renderApp(wsPath('/points/P0002'), { backend });
    await mine();
    await user.click(button('Change your rating of P0002'));
    const form = await dialog();
    expect(within(form).getByRole('radio', { name: 'Not worth it' })).toBe(document.activeElement);
    await user.keyboard('{Shift>}{Tab}{/Shift}'); // from the checked radio, the first stop, to the last one
    expect(form.contains(document.activeElement)).toBe(true);
    expect(document.activeElement?.tagName).toBe('BUTTON');
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(button('Change your rating of P0002')).toBe(document.activeElement);
  });

  it.each([{ isComposing: true }, { keyCode: 229 }])('leaves Escape to the input method while it composes (%o)', async (composing) => {
    const { user } = renderApp(wsPath('/points/P0002'));
    await mine();
    await user.click(button('Rate this research point'));
    const form = await dialog();
    const field = within(form).getByLabelText(/^Why\?/) as HTMLTextAreaElement;
    await user.type(field, '写好的半句话');
    fireEvent.keyDown(field, { key: 'Escape', ...composing });
    expect(await dialog()).toBe(form);
    expect(field.value).toBe('写好的半句话');
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('can not be changed in a read-only project', async () => {
    const backend = createMockBackend({ readOnly: 'schema' });
    renderApp(wsPath('/points/P0002'), { backend });
    await mine();
    await screen.findByTestId('read-only-banner');
    expect(button('Rate this research point').disabled).toBe(true);
  });
});
