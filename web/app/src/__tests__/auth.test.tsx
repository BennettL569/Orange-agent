import { screen, waitFor } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { createMockBackend } from '../mocks/backend';
import { renderApp, requestsTo } from '../test/renderApp';

describe('auth bootstrap', () => {
  it('exchanges ?code= for a session and removes it from the URL', async () => {
    window.history.replaceState(null, '', '/?code=one-time-123&x=1#top');
    const { backend } = renderApp('/');
    expect(await screen.findByRole('heading', { name: 'Workspaces' })).toBeTruthy();
    const [req] = requestsTo(backend, 'POST', /^\/auth\/session$/);
    expect(req?.body).toEqual({ code: 'one-time-123' });
    expect(req?.headers.get('X-Orange-Client')).toBe('web');
    expect(window.location.search).toBe('?x=1');
    expect(window.location.hash).toBe('#top');
  });

  it('shows the "run orange web again" page when the code was already used', async () => {
    window.history.replaceState(null, '', '/?code=expired');
    renderApp('/');
    expect(await screen.findByRole('heading', { name: 'Not signed in' })).toBeTruthy();
    expect(screen.getByText('orange web')).toBeTruthy();
    expect(window.location.search).toBe('');
  });

  it('keeps the session when an already-used link is opened again while signed in', async () => {
    window.history.replaceState(null, '', '/?code=used');
    renderApp('/');
    expect(await screen.findByRole('heading', { name: 'Workspaces' })).toBeTruthy();
    expect(screen.queryByRole('heading', { name: 'Not signed in' })).toBeNull();
  });

  it('signs out from the header', async () => {
    const userEvent = (await import('@testing-library/user-event')).default;
    const { backend } = renderApp('/');
    await screen.findByRole('heading', { name: 'Workspaces' });
    await userEvent.setup().click(screen.getByTestId('sign-out'));
    expect(await screen.findByRole('heading', { name: 'Not signed in' })).toBeTruthy();
    const [req] = requestsTo(backend, 'DELETE', /^\/auth\/session$/);
    expect(req?.headers.get('X-Orange-Client')).toBe('web');
  });

  it('says what to do when the server is from before the update (API 3) and still runs', async () => {
    const backend = createMockBackend();
    const { fetch } = backend;
    backend.fetch = async (input, init) =>
      String(input).endsWith('/version') ? Response.json({ name: 'orange', version: '0.1.0', api_version: 3 }) : fetch(input, init);
    renderApp('/', { backend });
    expect(await screen.findByText(/run “orange server stop” in a terminal, then “orange web”/)).toBeTruthy();
  });

  it('shows the same page on any 401', async () => {
    const backend = createMockBackend();
    backend.failNext('GET', /^\/workspaces$/, 401, 'auth.required', 'No session');
    renderApp('/', { backend });
    await waitFor(() => expect(screen.getByRole('heading', { name: 'Not signed in' })).toBeTruthy());
  });

  it('goes on with the page after the next sign-in, and reads it again', async () => {
    const userEvent = (await import('@testing-library/user-event')).default;
    const backend = createMockBackend();
    backend.failNext('GET', /^\/workspaces$/, 401, 'auth.required', 'No session');
    renderApp('/', { backend });
    await userEvent.setup().click(await screen.findByRole('button', { name: 'I signed in again — go on' }));
    expect(await screen.findByRole('heading', { name: 'Workspaces' })).toBeTruthy();
    await waitFor(() => expect(screen.queryByRole('heading', { name: 'Not signed in' })).toBeNull());
    expect(await screen.findByRole('link', { name: /Neural operators/ })).toBeTruthy();
  });

  it('can be used again after a sign-out and the next sign-in', async () => {
    const userEvent = (await import('@testing-library/user-event')).default;
    const { backend } = renderApp('/');
    const user = userEvent.setup();
    await screen.findByRole('heading', { name: 'Workspaces' });
    for (let n = 0; n < 2; n += 1) {
      await user.click(await screen.findByTestId('sign-out'));
      const goOn = await screen.findByRole('button', { name: 'I signed in again — go on' });
      await user.click(goOn);
      expect((await screen.findByRole('alert')).textContent).toMatch(/^This browser is not signed in yet\./);
      await backend.fetch('/api/auth/session', { method: 'POST', body: JSON.stringify({ code: 'new' }), headers: { 'X-Orange-Client': 'web' } });
      await user.click(goOn);
      expect(await screen.findByRole('heading', { name: 'Workspaces' })).toBeTruthy();
    }
  });
});

describe('auth bootstrap with the browser router (production wiring)', () => {
  it('removes ?code= before the router reads the location, so filters never write it back', async () => {
    const { render } = await import('@testing-library/react');
    const userEvent = (await import('@testing-library/user-event')).default;
    const { createBrowserRouter, RouterProvider } = await import('react-router');
    const { createClient } = await import('@orange/sdk');
    const { AppProviders, createQueryClient } = await import('../AppProviders');
    const { takeAuthCode } = await import('../auth/AuthGate');
    const { routes } = await import('../routes');
    const { WS_ID } = await import('../mocks/fixtures');

    window.history.replaceState(null, '', `/w/${WS_ID}/points?view=list&code=deep-link-code#top`);
    const backend = createMockBackend();
    const authCode = takeAuthCode(); // main.tsx order: before createBrowserRouter
    expect(authCode).toBe('deep-link-code');
    expect(window.location.search).toBe('?view=list');
    const router = createBrowserRouter(routes);
    expect(router.state.location.search).toBe('?view=list');

    render(
      <AppProviders services={{ client: createClient({ fetch: backend.fetch }), eventSource: backend.eventSource }} queryClient={createQueryClient()} initialLocale="en" authCode={authCode}>
        <RouterProvider router={router} />
      </AppProviders>,
    );
    await screen.findByTestId('row-P0001');
    expect(requestsTo(backend, 'POST', /^\/auth\/session$/)[0]?.body).toEqual({ code: 'deep-link-code' });

    await userEvent.setup().click(screen.getByLabelText('Needs my input'));
    await waitFor(() => expect(window.location.search).toContain('needs=1'));
    expect(window.location.search).not.toContain('code');
    expect(router.state.location.search).not.toContain('code');
  });
});

describe('expired session on the event stream', () => {
  it('probes an authenticated endpoint when the browser closes the stream and shows the sign-in page on 401', async () => {
    const { wsPath } = await import('../test/renderApp');
    const backend = createMockBackend();
    renderApp(wsPath('/points'), { backend });
    await screen.findByTestId('card-P0001');
    await waitFor(() => expect(backend.sources.size).toBe(1));
    const [source] = [...backend.sources];
    backend.failNext('GET', /^\/workspaces\/[^/]+$/, 401, 'auth.required', 'No session');
    // EventSource gives up after an HTTP 401 (readyState CLOSED) without exposing the status.
    source!.readyState = 2;
    source!.onerror?.(new Event('error'));
    expect(await screen.findByRole('heading', { name: 'Not signed in' })).toBeTruthy();
  });
});
