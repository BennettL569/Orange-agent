import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { createBrowserRouter, RouterProvider } from 'react-router';
import { createClient } from '@orange/sdk';
import { AppProviders, createQueryClient } from './AppProviders';
import { takeAuthCode } from './auth/AuthGate';
import { authStore } from './auth/authStore';
import { routes } from './routes';
import type { Services } from './services';
import './styles.css';

async function createServices(): Promise<Services> {
  if (import.meta.env.VITE_ORANGE_MOCK === '1') {
    // Dev-only mock backend (`pnpm dev:mock`); tree-shaken from production builds.
    const { createMockBackend } = await import('./mocks/backend');
    const backend = createMockBackend({ simulate: true, latencyMs: 150 });
    return {
      client: createClient({ fetch: backend.fetch, onUnauthorized: () => authStore.markUnauthorized() }),
      eventSource: backend.eventSource,
      chatFetch: backend.fetch,
      mock: true,
    };
  }
  return { client: createClient({ onUnauthorized: () => authStore.markUnauthorized() }) };
}

// Before anything else (and before the router reads the location): take the one-time code out of the URL.
const authCode = takeAuthCode();

void createServices().then((services) => {
  const router = createBrowserRouter(routes);
  const queryClient = createQueryClient();
  createRoot(document.getElementById('root')!).render(
    <StrictMode>
      <AppProviders services={services} queryClient={queryClient} authCode={authCode}>
        <RouterProvider router={router} />
      </AppProviders>
    </StrictMode>,
  );
});
