import { screen, waitFor, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
// The page is a chunk of its own (routes.tsx): loaded here, with the other modules, and not within the
// one second a `findBy…` waits, which a busy machine needs for it alone.
import '../pages/ChatPage';
import { renderApp, requestsTo, wsPath } from '../test/renderApp';

const message = () => screen.findByLabelText('Message');

describe('chat history: reopen a conversation', () => {
  it('reload reopens the messages, tool rows and the open AskUser card; answering sends a tool message', async () => {
    const backend = createMockBackend();
    const first = renderApp(wsPath('/chat'), { backend });
    await first.user.type(await message(), 'hello{Enter}');
    await screen.findByTestId('ask-user', {}, { timeout: 3000 });
    const thread = (requestsTo(backend, 'POST', /\/chat$/)[0]!.body as { threadId: string }).threadId;
    first.unmount();

    // a fresh page at /chat/<id> reopens the stored conversation
    const second = renderApp(wsPath(`/chat/${thread}`), { backend });
    const log = await screen.findByRole('log', { name: 'Conversation' });
    expect(await within(log).findByText('hello', {}, { timeout: 3000 })).toBeTruthy();
    expect(screen.getByText('list_points')).toBeTruthy();
    const card = await screen.findByTestId('ask-user', {}, { timeout: 3000 });
    // answering resumes with a tool message on top of the loaded history
    await second.user.click(within(card).getByRole('button', { name: /Run the 3-seed MVE/ }));
    await second.user.click(within(card).getByRole('button', { name: 'Answer' }));
    expect(await screen.findByText(/Thanks — noted/, {}, { timeout: 3000 })).toBeTruthy();
    const posts = requestsTo(backend, 'POST', /\/chat$/);
    const last = posts[posts.length - 1]!.body as { threadId: string; messages: { role: string; toolCallId?: string }[] };
    expect(last.threadId).toBe(thread);
    expect(last.messages.at(-1)!.role).toBe('tool');
  });

  it('a failed first turn (404) reopens as an empty conversation with that id', async () => {
    const backend = createMockBackend();
    renderApp(wsPath('/chat/never-saved'), { backend });
    // nothing stored: the empty prompt is shown, no error
    expect(await screen.findByText(/Ask about your research points/, {}, { timeout: 3000 })).toBeTruthy();
    expect(screen.queryByRole('alert')).toBeNull();
  });
});

describe('chat history: the conversation list', () => {
  it('lists conversations, opens one, renames and deletes it', async () => {
    const { user, backend, router } = renderApp(wsPath('/chat'));
    await user.type(await message(), 'hello{Enter}');
    await screen.findByTestId('ask-user', {}, { timeout: 3000 });
    const thread = (requestsTo(backend, 'POST', /\/chat$/)[0]!.body as { threadId: string }).threadId;

    const list = await screen.findByTestId('chat-conversations');
    await waitFor(() => expect(within(list).getByText('hello')).toBeTruthy());
    // the current conversation is highlighted
    expect(within(list).getByRole('link', { name: 'hello' }).closest('li')!.getAttribute('aria-current')).toBe('page');

    // rename
    await user.click(within(list).getByRole('button', { name: 'Rename hello' }));
    const input = await screen.findByLabelText('Title');
    await user.clear(input);
    await user.type(input, 'My research');
    await user.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() => expect(within(list).getByText('My research')).toBeTruthy());
    expect(requestsTo(backend, 'PATCH', new RegExp(`/conversations/${thread}$`))).toHaveLength(1);

    // delete asks first, then works; deleting the open conversation returns to a draft
    await user.click(within(list).getByRole('button', { name: 'Delete My research' }));
    const dialog = await screen.findByRole('dialog');
    expect(within(dialog).getByText(/Delete this conversation and its attached files/)).toBeTruthy();
    await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(requestsTo(backend, 'DELETE', new RegExp(`/conversations/${thread}$`))).toHaveLength(1));
    await waitFor(() => expect(router.state.location.pathname).toBe(wsPath('/chat')));
  });
});

describe('chat history: expandable tool calls', () => {
  it('expanding a tool row shows the arguments and the result', async () => {
    const { user } = renderApp(wsPath('/chat'));
    await user.type(await message(), 'hello{Enter}');
    await screen.findByTestId('ask-user', {}, { timeout: 3000 });
    const rows = screen.getAllByTestId('tool-call');
    const listRow = rows.find((r) => within(r).queryByText('list_points'))!;
    await user.click(within(listRow).getByRole('button', { name: /Show details of/ }));
    expect(within(listRow).getByText('Arguments')).toBeTruthy();
    expect(within(listRow).getByText('Result')).toBeTruthy();
    expect(within(listRow).getByText(/Keys and tokens are masked/)).toBeTruthy();
    // the result is the tool message content
    expect(within(listRow).getByText(/Physics-consistent neural operator/)).toBeTruthy();
  });
});

describe('chat history: the exploration job card', () => {
  it('shows the phase and agents and links to the explore page', async () => {
    const { user } = renderApp(wsPath('/chat'));
    await user.type(await message(), 'please explore this direction{Enter}');
    const card = await screen.findByTestId('chat-job-card', {}, { timeout: 3000 });
    expect(within(card).getByTestId('chat-job-phase')).toBeTruthy();
    expect(within(card).getByTestId('chat-job-agents')).toBeTruthy();
    expect(within(card).getByTestId('chat-job-open').getAttribute('href')).toContain('/explore/J0003');
  });
});

describe('chat history: draft URL', () => {
  it('the first send of a draft puts the id in the URL', async () => {
    const { user, backend, router } = renderApp(wsPath('/chat'));
    expect(router.state.location.pathname).toBe(wsPath('/chat'));
    await user.type(await message(), 'hello{Enter}');
    await screen.findByTestId('ask-user', {}, { timeout: 3000 });
    const thread = (requestsTo(backend, 'POST', /\/chat$/)[0]!.body as { threadId: string }).threadId;
    expect(router.state.location.pathname).toBe(wsPath(`/chat/${thread}`));
  });
});

async function makeSavedConversation(backend: ReturnType<typeof createMockBackend>) {
  const first = renderApp(wsPath('/chat'), { backend });
  await first.user.type(await message(), 'hello{Enter}');
  await screen.findByTestId('ask-user', {}, { timeout: 3000 });
  const thread = (requestsTo(backend, 'POST', /\/chat$/)[0]!.body as { threadId: string }).threadId;
  first.unmount();
  return thread;
}

describe('chat history: state isolation (F18)', () => {
  it('sending is disabled while a conversation loads; New conversation is not stuck and drops nothing', async () => {
    const backend = createMockBackend();
    const thread = await makeSavedConversation(backend);
    let release!: () => void;
    const gate = new Promise<void>((r) => {
      release = r;
    });
    const original = backend.fetch;
    backend.fetch = async (input, init) => {
      if (typeof input === 'string' && input.includes(`/conversations/${thread}`) && (init.method ?? 'GET') === 'GET') {
        await gate;
      }
      return original(input, init);
    };
    const second = renderApp(wsPath(`/chat/${thread}`), { backend });
    const textarea = (await screen.findByLabelText('Message')) as HTMLTextAreaElement;
    await waitFor(() => expect(textarea.disabled).toBe(true)); // disabled while loading
    await second.user.click(screen.getByRole('button', { name: 'New conversation' }));
    await waitFor(() => expect((screen.getByLabelText('Message') as HTMLTextAreaElement).disabled).toBe(false));
    expect(requestsTo(backend, 'DELETE', /\/attachments$/)).toHaveLength(0); // a saved conversation keeps them
    release();
  });

  it('a failed load can be retried and then shows the transcript', async () => {
    const backend = createMockBackend();
    const thread = await makeSavedConversation(backend);
    backend.failNext('GET', new RegExp(`/conversations/${thread}$`), 500, 'internal', 'oops');
    const second = renderApp(wsPath(`/chat/${thread}`), { backend });
    const retry = await screen.findByRole('button', { name: 'Try again' }, { timeout: 3000 });
    await second.user.click(retry);
    const log = screen.getByRole('log', { name: 'Conversation' });
    expect(await within(log).findByText('hello', {}, { timeout: 3000 })).toBeTruthy();
    expect(requestsTo(backend, 'GET', new RegExp(`/conversations/${thread}$`)).length).toBeGreaterThanOrEqual(2);
  });

  it('New conversation after messages exist on a saved conversation does not drop attachments', async () => {
    const { user, backend } = renderApp(wsPath('/chat'));
    await user.type(await message(), 'hello{Enter}');
    await screen.findByTestId('ask-user', {}, { timeout: 3000 });
    await user.click(screen.getByRole('button', { name: 'New conversation' }));
    await waitFor(() => expect(screen.queryByTestId('ask-user')).toBeNull());
    expect(requestsTo(backend, 'DELETE', /\/attachments$/)).toHaveLength(0);
  });
});

describe('chat history: a streaming run blocks delete (F26)', () => {
  it('deleting a conversation whose run is streaming is refused', async () => {
    const { user, backend } = renderApp(wsPath('/chat'));
    await user.type(await message(), 'hello{Enter}');
    await screen.findByTestId('ask-user', {}, { timeout: 3000 });
    const thread = (requestsTo(backend, 'POST', /\/chat$/)[0]!.body as { threadId: string }).threadId;
    backend.chatSkills.activeThreads.add(thread); // the scripted run is streaming
    const list = await screen.findByTestId('chat-conversations');
    await user.click(within(list).getByRole('button', { name: 'Delete hello' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(requestsTo(backend, 'DELETE', new RegExp(`/conversations/${thread}$`))).toHaveLength(1));
    // the delete was refused: the conversation is still listed
    await waitFor(() => expect(within(list).getByText('hello')).toBeTruthy());
    backend.chatSkills.activeThreads.delete(thread);
  });
});

describe('chat history: a failed tool call (F22)', () => {
  it('shows the failed state, not finished', async () => {
    const { default: ChatToolCall } = await import('../components/ChatToolCall');
    const { render } = await import('@testing-library/react');
    const { I18nProvider } = await import('../i18n/I18nProvider');
    render(
      <I18nProvider initialLocale="en">
        <ChatToolCall call={{ id: 'c1', name: 'list_points', args: '{}' }} result={{ content: 'boom', error: 'failed' }} state="failed" ws="w1" />
      </I18nProvider>,
    );
    expect(screen.getByText('failed')).toBeTruthy();
    expect(screen.queryByText('finished')).toBeNull();
  });
});

describe('chat history: deleting the open conversation (F19)', () => {
  it('resets to a fresh draft and the next send uses a different thread id', async () => {
    const { user, backend } = renderApp(wsPath('/chat'));
    await user.type(await message(), 'hello{Enter}');
    await screen.findByTestId('ask-user', {}, { timeout: 3000 });
    const firstThread = (requestsTo(backend, 'POST', /\/chat$/)[0]!.body as { threadId: string }).threadId;
    const list = await screen.findByTestId('chat-conversations');
    await user.click(within(list).getByRole('button', { name: 'Delete hello' }));
    const dialog = await screen.findByRole('dialog');
    await user.click(within(dialog).getByRole('button', { name: 'Delete' }));
    await waitFor(() => expect(screen.queryByTestId('ask-user')).toBeNull());
    expect(await screen.findByText(/Ask about your research points/, {}, { timeout: 3000 })).toBeTruthy();
    await user.type(await message(), 'again{Enter}');
    await screen.findByTestId('ask-user', {}, { timeout: 3000 });
    const posts = requestsTo(backend, 'POST', /\/chat$/);
    const secondThread = (posts[posts.length - 1]!.body as { threadId: string }).threadId;
    expect(secondThread).not.toBe(firstThread);
  });
});