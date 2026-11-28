import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('inbox', () => {
  it('lists blocking questions first with why/options and answers with an option', async () => {
    const { user, backend } = renderApp(wsPath('/inbox'));
    await screen.findByTestId('question-Q0001');
    const order = screen.getAllByTestId(/^question-/).map((el) => el.dataset.testid);
    expect(order).toEqual(['question-Q0001', 'question-Q0003', 'question-Q0002']);

    const card = screen.getByTestId('question-Q0001');
    expect(within(card).getByText(/will not pick one for you/)).toBeTruthy();
    expect(within(card).getByText('Blocking')).toBeTruthy();
    const submit = within(card).getByRole('button', { name: 'Send answer' });
    expect((submit as HTMLButtonElement).disabled).toBe(true);

    await user.click(within(card).getByLabelText("2. NIMS plus your lab's Ti-6Al-4V tests"));
    await user.click(submit);

    await waitFor(() => expect(screen.queryByTestId('question-Q0001')).toBeNull());
    const [req] = requestsTo(backend, 'POST', /\/questions\/Q0001\/answer$/);
    expect(req?.body).toEqual({ answer: "NIMS plus your lab's Ti-6Al-4V tests", option_index: 1 });
    expect(req?.headers.get('X-Orange-Client')).toBe('web');
    const answered = await screen.findByTestId('answered-Q0001');
    expect(answered.textContent).toMatch(/NIMS plus your lab/);
    // answering the only blocking question of P0003 clears its needs_input flag
    expect(backend.state.points.find((p) => p.id === 'P0003')?.flags.needs_input).toBe(false);
  });

  it('accepts a free-text answer and filters by point', async () => {
    const { user, backend } = renderApp(wsPath('/inbox?point=P0003'));
    const card = await screen.findByTestId('question-Q0001');
    expect(screen.queryByTestId('question-Q0002')).toBeNull();
    await user.type(within(card).getByLabelText(/write your own answer/), 'Only the public NIMS data, CC-BY subset');
    await user.click(within(card).getByRole('button', { name: 'Send answer' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/questions\/Q0001\/answer$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/questions\/Q0001\/answer$/)[0]?.body).toEqual({
      answer: 'Only the public NIMS data, CC-BY subset',
    });
  });
});

describe('inbox: option plus note, deep links', () => {
  it('keeps the chosen option when a note is added', async () => {
    const { user, backend } = renderApp(wsPath('/inbox'));
    const card = await screen.findByTestId('question-Q0001');
    await user.click(within(card).getByLabelText("2. NIMS plus your lab's Ti-6Al-4V tests"));
    const note = within(card).getByLabelText('Add a note to your choice (optional)');
    await user.type(note, 'only the 2024 batch');
    // the option stays selected (and highlighted) while typing
    expect((within(card).getByLabelText("2. NIMS plus your lab's Ti-6Al-4V tests") as HTMLInputElement).checked).toBe(true);
    await user.click(within(card).getByRole('button', { name: 'Send answer' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/questions\/Q0001\/answer$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/questions\/Q0001\/answer$/)[0]?.body).toEqual({
      answer: "NIMS plus your lab's Ti-6Al-4V tests — only the 2024 batch",
      option_index: 1,
    });
  });

  it('can clear a chosen option and answer in free text instead', async () => {
    const { user, backend } = renderApp(wsPath('/inbox'));
    const card = await screen.findByTestId('question-Q0002');
    await user.click(within(card).getByLabelText('2. Full reasons'));
    await user.click(within(card).getByRole('button', { name: 'Clear choice' }));
    await user.type(within(card).getByLabelText(/write your own answer/), 'Only for points dropped in the last round');
    await user.click(within(card).getByRole('button', { name: 'Send answer' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/questions\/Q0002\/answer$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/questions\/Q0002\/answer$/)[0]?.body).toEqual({ answer: 'Only for points dropped in the last round' });
  });

  it('scrolls to the question named in the URL hash once loaded', async () => {
    const scrolled: string[] = [];
    const original = Element.prototype.scrollIntoView;
    Element.prototype.scrollIntoView = function (this: Element) {
      scrolled.push(this.id);
    };
    try {
      renderApp(wsPath('/inbox#Q0003'));
      await screen.findByTestId('question-Q0003');
      await waitFor(() => expect(scrolled).toContain('Q0003'));
      expect(document.activeElement?.id).toBe('Q0003');
    } finally {
      Element.prototype.scrollIntoView = original;
    }
  });
});

describe('inbox: option numbering (contract: servers send plain options, clients number them)', () => {
  it('numbers options 1..n and strips a numbering prefix an older server may still send', async () => {
    const backend = createMockBackend();
    const q = backend.state.questions.find((x) => x.id === 'Q0001')!;
    q.options = ['1. Public NIMS fatigue database only', "2. NIMS plus your lab's Ti-6Al-4V tests", '3D crystal-plasticity FEM data'];
    const { user } = renderApp(wsPath('/inbox'), { backend });
    const card = await screen.findByTestId('question-Q0001');
    const labels = within(card)
      .getAllByRole('radio')
      .map((r) => r.closest('label')?.textContent);
    expect(labels).toEqual(['1. Public NIMS fatigue database only', "2. NIMS plus your lab's Ti-6Al-4V tests", '3. 3D crystal-plasticity FEM data']);
    // the answer carries the option exactly as the server listed it
    await user.click(within(card).getByLabelText('1. Public NIMS fatigue database only'));
    await user.click(within(card).getByRole('button', { name: 'Send answer' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/questions\/Q0001\/answer$/)).toHaveLength(1));
    expect(requestsTo(backend, 'POST', /\/questions\/Q0001\/answer$/)[0]?.body).toEqual({
      answer: '1. Public NIMS fatigue database only',
      option_index: 0,
    });
  });
});
