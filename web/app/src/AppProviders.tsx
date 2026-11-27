import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';
import { isApiError } from '@orange/sdk';
import { AuthGate } from './auth/AuthGate';
import { ToastProvider } from './components/Toasts';
import type { Locale } from './i18n/catalogs';
import { I18nProvider } from './i18n/I18nProvider';
import { ServicesProvider, type Services } from './services';
import { ThemeProvider } from './theme';

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        staleTime: 15_000,
        refetchOnWindowFocus: false,
        // Live updates come over SSE; retry transient failures only (never 4xx).
        retry: (count, error) => !(isApiError(error) && error.status >= 400 && error.status < 500) && count < 2,
      },
      mutations: { retry: false },
    },
  });
}

/** Everything except the router: shared by main.tsx and the tests. */
export function AppProviders({
  services,
  queryClient,
  initialLocale,
  authCode,
  children,
}: {
  services: Services;
  queryClient: QueryClient;
  initialLocale?: Locale;
  /** One-time code taken from the URL by `takeAuthCode()` before the router was created. */
  authCode?: string | null;
  children: ReactNode;
}) {
  return (
    <ServicesProvider services={services}>
      <QueryClientProvider client={queryClient}>
        <I18nProvider initialLocale={initialLocale}>
          <ThemeProvider>
            <ToastProvider>
              <AuthGate authCode={authCode}>{children}</AuthGate>
            </ToastProvider>
          </ThemeProvider>
        </I18nProvider>
      </QueryClientProvider>
    </ServicesProvider>
  );
}
