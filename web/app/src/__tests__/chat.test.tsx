import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { LOCALE_STORAGE_KEY } from '../i18n/I18nProvider';
import { createMockBackend } from '../mocks/backend';
// The page is a chunk of its own (routes.tsx): loaded here, with the other modules, and not within the
// one second a `findBy…` waits, which a busy machine needs for it alone.
import '../pages/ChatPage';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

describe('chat (AG-UI)', () => {
  it('streams text and tool chips, then resumes the run with an AskUser answer', async () => {
    const { user, backend } = renderApp(wsPath('/chat'));
    const input = await screen.findByLabelText('Message');
    await user.type(input, 'What should I do next?');
    await user.keyboard('{Enter}');

    const card = await screen.findByTestId('ask-user', {}, { timeout: 3000 });
    expect(screen.getByText(/look at the current research points/)).toBeTruthy();
    expect(screen.getByText('list_points')).toBeTruthy();
    const first = requestsTo(backend, 'POST', /\/chat$/)[0]!;
    expect(first.headers.get('X-Orange-Client')).toBe('web');
    expect((first.body as { protocolVersion?: string }).protocolVersion).toBe('1.0');

    const answer = within(card).getByRole('button', { name: 'Answer' });
    expect((answer as HTMLButtonElement).disabled).toBe(true);
    await user.click(within(card).getByRole('button', { name: /Run the 3-seed MVE/ }));
    // option descriptions are visible text, not a tooltip
    expect(within(card).getByText('≈2 GPU hours')).toBeTruthy();
    await user.click(answer);

    expect(await screen.findByText(/Thanks — noted/, {}, { timeout: 3000 })).toBeTruthy();
    await waitFor(() => expect(screen.queryByTestId('ask-user')).toBeNull());
    const second = requestsTo(backend, 'POST', /\/chat$/)[1]!;
    const messages = (second.body as { messages: { role: string; content: string; toolCallId?: string }[] }).messages;
    const tool = messages.at(-1)!;
    expect(tool.role).toBe('tool');
    expect(JSON.parse(tool.content)).toEqual({ 'Next step': ['Run the 3-seed MVE'] });
  });
});

describe('chat (AG-UI): pending questions and approvals', () => {
  it('does not send a new message with Enter while an AskUser question is pending', async () => {
    const { user, backend } = renderApp(wsPath('/chat'));
    const input = await screen.findByLabelText('Message');
    await user.type(input, 'What next?{Enter}');
    await screen.findByTestId('ask-user', {}, { timeout: 3000 });
    await user.type(input, 'Actually, something else{Enter}');
    expect(requestsTo(backend, 'POST', /\/chat$/)).toHaveLength(1);
    expect(screen.getByTestId('chat-answer-first')).toBeTruthy();
    expect((input as HTMLTextAreaElement).value).toBe('Actually, something else');
  });

  it('answers with free text ("Other") and can decline', async () => {
    const { user, backend } = renderApp(wsPath('/chat'));
    await user.type(await screen.findByLabelText('Message'), 'Hi{Enter}');
    let card = await screen.findByTestId('ask-user', {}, { timeout: 3000 });
    await user.type(within(card).getByLabelText('Other:'), 'Ask a domain expert first');
    await user.click(within(card).getByRole('button', { name: 'Answer' }));
    await screen.findByText(/Thanks — noted/, {}, { timeout: 3000 });
    const tool = (requestsTo(backend, 'POST', /\/chat$/)[1]!.body as { messages: { role: string; content: string }[] }).messages.at(-1)!;
    expect(JSON.parse(tool.content)).toEqual({ 'Next step': ['Ask a domain expert first'] });

    await user.type(screen.getByLabelText('Message'), 'And now?{Enter}');
    await waitFor(() => expect(screen.getAllByTestId('ask-user')).toHaveLength(1), { timeout: 3000 });
    card = screen.getByTestId('ask-user');
    await user.click(within(card).getByRole('button', { name: 'Decline to answer' }));
    await waitFor(() => expect(requestsTo(backend, 'POST', /\/chat$/)).toHaveLength(4));
    const declined = (requestsTo(backend, 'POST', /\/chat$/)[3]!.body as { messages: { role: string; content: string }[] }).messages.at(-1)!;
    expect(declined.role).toBe('tool');
    expect(declined.content).toMatch(/^The user declined to answer\./);
  });

  it('asks for approval on an interrupt and resumes the run with resume[]', async () => {
    const { user, backend } = renderApp(wsPath('/chat'));
    await user.type(await screen.findByLabelText('Message'), 'Please archive P0009{Enter}');
    const approval = await screen.findByTestId('approval', {}, { timeout: 3000 });
    expect(within(approval).getByText(/Approve archive_point/)).toBeTruthy();
    expect((screen.getByRole('button', { name: 'Send' }) as HTMLButtonElement).disabled).toBe(true);
    await user.click(within(approval).getByRole('button', { name: 'Allow' }));
    expect(await screen.findByText(/P0009 is archived/, {}, { timeout: 3000 })).toBeTruthy();
    const resumed = requestsTo(backend, 'POST', /\/chat$/)[1]!.body as { resume?: unknown[] };
    expect(resumed.resume).toEqual([
      expect.objectContaining({ interruptId: 'int-call-archive-' + String((requestsTo(backend, 'POST', /\/chat$/)[0]!.body as { runId: string }).runId), status: 'resolved', payload: { approved: true } }),
    ]);
    expect(screen.queryByTestId('approval')).toBeNull();
  });

  it('shows an unreadable AskUser card as an error that can be declined', async () => {
    const { AskUserCard } = await import('../pages/ChatPage');
    const { render } = await import('@testing-library/react');
    const { I18nProvider } = await import('../i18n/I18nProvider');
    const answers: unknown[] = [];
    render(
      <I18nProvider initialLocale="en">
        <AskUserCard args='{"questions": "oops"' onSubmit={(a) => answers.push(a)} />
      </I18nProvider>,
    );
    const card = screen.getByTestId('ask-user-invalid');
    expect(card.textContent).toContain('{"questions": "oops"');
    expect(within(card).queryByRole('button', { name: 'Answer' })).toBeNull();
    await userEvent.setup().click(within(card).getByRole('button', { name: 'Decline to answer' }));
    expect(answers).toEqual(['declined']);
  });

  it('shows the "run orange web again" page when the chat request gets a 401', async () => {
    const backend = createMockBackend();
    backend.failNext('POST', /\/chat$/, 401, 'auth.required', 'No session');
    const { user } = renderApp(wsPath('/chat'), { backend });
    await user.type(await screen.findByLabelText('Message'), 'Hello{Enter}');
    expect(await screen.findByRole('heading', { name: 'Not signed in' }, { timeout: 3000 })).toBeTruthy();
  });
});

describe('chat attachments (the conversation knowledge layer)', () => {
  it('attaches files to the conversation and removes one', async () => {
    const { user, backend } = renderApp(wsPath('/chat'));
    const picker = await screen.findByLabelText('Attach files');
    await user.upload(picker, [
      new File(['# Notes\n\nLocal results.'], 'notes.md', { type: 'text/markdown' }),
      new File(['plain text'], 'extra.txt', { type: 'text/plain' }),
    ]);
    const list = await screen.findByRole('list', { name: 'Attached files' });
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(2));
    const posts = requestsTo(backend, 'POST', /\/chat\/[^/]+\/attachments$/);
    expect(posts).toHaveLength(2);
    const sent = posts[0]!.body as { name: string; content_base64: string; overwrite: boolean };
    expect(sent.name).toBe('notes.md');
    expect(atob(sent.content_base64)).toBe('# Notes\n\nLocal results.');
    expect(sent.overwrite).toBe(true);
    expect(posts[0]!.headers.get('X-Orange-Client')).toBe('web');

    await user.click(within(list).getByRole('button', { name: 'Remove extra.txt' }));
    await waitFor(() => expect(within(list).getAllByRole('listitem')).toHaveLength(1));
    expect(requestsTo(backend, 'DELETE', /\/attachments\/extra\.txt$/)).toHaveLength(1);

    // the agent's run carries the thread id the files were attached to
    await user.type(screen.getByLabelText('Message'), 'Use my notes{Enter}');
    await screen.findByTestId('ask-user', {}, { timeout: 3000 });
    const thread = (requestsTo(backend, 'POST', /\/chat$/)[0]!.body as { threadId: string }).threadId;
    expect(posts[0]!.path).toContain(`/chat/${thread}/attachments`);

    // "New conversation" keeps a saved conversation's attachments: it can be reopened
    await user.click(screen.getByRole('button', { name: 'New conversation' }));
    await waitFor(() => expect(screen.queryByRole('list', { name: 'Attached files' })).toBeNull());
    expect(requestsTo(backend, 'DELETE', new RegExp(`/chat/${thread}/attachments$`))).toHaveLength(0);
  });

  it('drops the attachments of a draft that never got a message', async () => {
    const { user, backend } = renderApp(wsPath('/chat'));
    const picker = await screen.findByLabelText('Attach files');
    await user.upload(picker, [new File(['# Notes'], 'notes.md', { type: 'text/markdown' })]);
    await screen.findByRole('list', { name: 'Attached files' });
    const posts = requestsTo(backend, 'POST', /\/chat\/[^/]+\/attachments$/);
    const thread = posts[0]!.path.match(/\/chat\/([^/]+)\/attachments$/)![1]!;
    await user.click(screen.getByRole('button', { name: 'New conversation' }));
    await waitFor(() => expect(requestsTo(backend, 'DELETE', new RegExp(`/chat/${thread}/attachments$`))).toHaveLength(1));
  });

  it('refuses other file types before sending them', async () => {
    const { backend } = renderApp(wsPath('/chat'));
    const picker = await screen.findByLabelText('Attach files');
    // the picker's `accept` filter can be bypassed (drag and drop, "all files"): the type is checked again
    fireEvent.change(picker, { target: { files: [new File(['x'], 'slides.pptx')] } });
    expect((await screen.findByRole('alert')).textContent).toMatch(/slides\.pptx was not attached/);
    expect(requestsTo(backend, 'POST', /\/attachments$/)).toHaveLength(0);
  });
});

describe('chat (AG-UI): run errors', () => {
  it('renders a RUN_ERROR by its code in the UI language, not the raw English message', async () => {
    const backend = createMockBackend();
    const original = backend.fetch;
    backend.fetch = (async (input, init) => {
      if (init?.method === 'POST' && /\/chat$/.test(String(input))) {
        const events = [
          { type: 'RUN_STARTED', threadId: 't', runId: 'r' },
          { type: 'RUN_ERROR', message: 'The model is not configured for this task.', code: 'runtime.invalid_answer' },
        ];
        const body = events.map((e) => `data: ${JSON.stringify({ ...e, timestamp: Date.now() })}\n\n`).join('');
        return new Response(body, { status: 200, headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } });
      }
      return original(input, init);
    }) as typeof backend.fetch;
    localStorage.setItem(LOCALE_STORAGE_KEY, 'zh-CN');
    const { user } = renderApp(wsPath('/chat'), { backend, locale: 'zh-CN' });
    await user.type(await screen.findByLabelText('消息'), '你好{Enter}');
    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toContain('这个回答与问题不匹配');
    expect(alert.textContent).not.toContain('The model is not configured');
  });
});
