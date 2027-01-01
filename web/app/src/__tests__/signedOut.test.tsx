import { act, renderHook, screen, waitFor, within } from '@testing-library/react';
import { QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, type EventSourceLike, type OrangeClient } from '@orange/sdk';
import { useApis, useDraftJob } from '../api/hooks';
import { createQueryClient } from '../AppProviders';
import { authStore } from '../auth/authStore';
import { createMockBackend, type MockBackend } from '../mocks/backend';
import { ServicesProvider } from '../services';
import { renderApp, wsPath } from '../test/renderApp';

/**
 * A page that cannot load (the session ended, the server fails) must not ask again and again: in a browser it
 * sent a thousand requests per second, and the server wrote each of them into its log.
 */
function refusing(backend: MockBackend, status: number, path: RegExp) {
  const { fetch, eventSource } = backend;
  const sent: { at: number; path: string }[] = [];
  const state = { on: true };
  const note = (url: string) => {
    const at = new URL(url, 'http://localhost').pathname.replace('/api', '');
    sent.push({ at: Date.now(), path: at });
    return state.on && path.test(at);
  };
  backend.fetch = async (input, init) => {
    if (!note(String(input))) return fetch(input, init);
    await new Promise((done) => setTimeout(done, 15)); // long enough for the page to be drawn without an answer
    return Response.json({ error: { code: status === 401 ? 'auth.required' : 'internal', message: 'no' } }, { status });
  };
  // as in a browser: the page only learns that the stream is closed
  backend.eventSource = (url, init) => {
    if (!note(url)) return eventSource(url, init);
    const source: EventSourceLike & { readyState: number } = { url, readyState: 0, onopen: null, onerror: null, addEventListener: () => undefined, close: () => void (source.readyState = 2) };
    setTimeout(() => {
      if (source.readyState === 2) return;
      source.readyState = 2;
      source.onerror?.(new Event('error'));
    }, 1);
    return source;
  };
  const streams = () => sent.filter((r) => r.path.endsWith('/events'));
  return { sent, streams, works: () => void (state.on = false) };
}
/** In steps: the page is drawn again, and its effects run, after each of them. */
const pass = async (ms: number) => {
  for (let n = 0; n < 50; n += 1) await act(() => vi.advanceTimersByTimeAsync(ms / 50));
};

describe('a page that cannot load', () => {
  afterEach(() => vi.useRealTimers());

  it.each(['/points', '', '/points/P0006/plan', '/points/rate', '/papers', '/papers/W0001', '/runs', '/settings'])('asks nothing more while signed out, and loads after the next sign-in: %s', async (page) => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const backend = createMockBackend();
    const { sent, streams, works } = refusing(backend, 401, /^\/(?!version)/);
    renderApp(wsPath(page), { backend });
    const goOn = await screen.findByRole('button', { name: 'I signed in again — go on' });
    await pass(300);
    const first = sent.length;
    expect(first).toBeLessThan(40); // each thing on the page once
    await pass(60_000);
    expect(sent).toHaveLength(first);
    expect(streams()).toHaveLength(0);

    works();
    act(() => goOn.click());
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'Not signed in' })).toBeNull());
    await pass(5_000);
    expect(streams()).toHaveLength(1);
    expect(backend.sources.size).toBe(1);
    expect(within(screen.getByRole('main')).queryByRole('alert')).toBeNull(); // nothing is left of the failed requests
    expect(document.querySelector('[role=status][data-state=open]')).not.toBeNull();
    expect(screen.getByText('Neural operators for structural mechanics')).toBeTruthy(); // the name of the project comes with the summary
  });

  it('waits longer each time when the server fails, and loads once it works', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const backend = createMockBackend();
    const { sent, streams, works } = refusing(backend, 500, /^\/workspaces\/./);
    renderApp(wsPath('/points'), { backend });
    await pass(300);
    expect(streams()).toHaveLength(1);
    await pass(60_000);
    const gaps = streams().slice(1).map((r, n) => Math.round((r.at - streams()[n]!.at) / 1000));
    expect(gaps).toEqual([1, 2, 4, 8, 16]);
    expect(sent.length).toBeLessThan(30);

    works();
    await pass(31_000);
    expect(await screen.findByTestId('card-P0001')).toBeTruthy();
    expect(backend.sources.size).toBe(1);
    const all = streams().length;
    await pass(60_000);
    expect(streams()).toHaveLength(all);
  });

  it('opens one stream when only the summary fails', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const backend = createMockBackend();
    const { sent, streams } = refusing(backend, 500, /^\/workspaces\/[^/]+$/);
    renderApp(wsPath('/points'), { backend });
    await pass(5_000);
    const first = sent.length;
    await pass(60_000);
    expect(streams()).toHaveLength(1);
    expect(sent).toHaveLength(first);
  });
});

describe('what is polled', () => {
  afterEach(() => vi.useRealTimers());

  const polled = {
    'the APIs, every 30 s': { ms: 30_000, use: (): unknown => useApis(), answer: [] },
    'a draft job, every 2 s': { ms: 2_000, use: (): unknown => useDraftJob('w', 'J0001', 'P0001'), answer: { id: 'J0001', state: 'running' } },
  };
  it.each(Object.entries(polled))('%s: not while signed out, and after a longer wait each time nobody answers', async (_, { ms, use, answer }) => {
    vi.useFakeTimers();
    let status = 0;
    const at: number[] = [];
    const ask = () => {
      at.push(Date.now());
      return status ? Promise.reject(new ApiError(status, 'x', 'no')) : Promise.resolve(answer);
    };
    const client = { listApis: ask, getJob: ask } as unknown as OrangeClient;
    const queryClient = createQueryClient();
    const wrapper = ({ children }: { children: ReactNode }) => (
      <ServicesProvider services={{ client }}>
        <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
      </ServicesProvider>
    );
    renderHook(use, { wrapper });
    await pass(ms * 3.5);
    expect(at).toHaveLength(4);

    status = 404;
    await pass(ms * 12);
    const waits = at.slice(3).map((t, n) => Math.round((t - at[n + 2]!) / ms));
    expect(waits).toEqual([1, 1, 1, 2, 4]);

    status = 401;
    act(() => authStore.markUnauthorized());
    await pass(ms * 50);
    const asked = at.length;
    expect(asked).toBeLessThan(10); // the one that was on its way
    await pass(ms * 200);
    expect(at).toHaveLength(asked);
  });
});
