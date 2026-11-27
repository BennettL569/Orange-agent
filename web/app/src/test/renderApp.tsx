import { render } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { createClient } from '@orange/sdk';
import { AppProviders, createQueryClient } from '../AppProviders';
import { takeAuthCode } from '../auth/AuthGate';
import { authStore } from '../auth/authStore';
import type { Locale } from '../i18n/catalogs';
import { createMockBackend, type MockBackend } from '../mocks/backend';
import { WS_ID } from '../mocks/fixtures';
import { routes } from '../routes';

export { WS_ID };
export const wsPath = (sub = '') => `/w/${WS_ID}${sub}`;

/** Render the real app (routes, providers) against the mock backend, at `path`. */
export function renderApp(path: string, opts: { backend?: MockBackend; locale?: Locale } = {}) {
  // Same order as main.tsx: the code leaves window.location before the router exists.
  const authCode = takeAuthCode();
  const backend = opts.backend ?? createMockBackend();
  const services = {
    client: createClient({ fetch: backend.fetch, onUnauthorized: () => authStore.markUnauthorized() }),
    eventSource: backend.eventSource,
    chatFetch: backend.fetch,
    mock: true,
  };
  const queryClient = createQueryClient();
  queryClient.setDefaultOptions({ queries: { ...queryClient.getDefaultOptions().queries, retry: false } });
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  const user = userEvent.setup();
  const utils = render(
    <AppProviders services={services} queryClient={queryClient} initialLocale={opts.locale ?? 'en'} authCode={authCode}>
      <RouterProvider router={router} />
    </AppProviders>,
  );
  return { ...utils, backend, router, queryClient, user };
}

/** Requests recorded by the mock backend that match method + path regex. */
export function requestsTo(backend: MockBackend, method: string, path: RegExp) {
  return backend.requests.filter((r) => r.method === method && path.test(r.path));
}
