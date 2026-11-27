import { createContext, useContext, type ReactNode } from 'react';
import type { EventSourceFactory, FetchLike, OrangeClient } from '@orange/sdk';

/** Transport dependencies, injected so the mock layer and tests can replace them. */
export interface Services {
  client: OrangeClient;
  /** EventSource replacement (mock mode / tests); default is the browser EventSource. */
  eventSource?: EventSourceFactory;
  /** fetch used by the AG-UI chat agent (mock mode / tests); default is the global fetch. */
  chatFetch?: FetchLike;
  /** True when running against the in-browser mock backend. */
  mock?: boolean;
}

const ServicesContext = createContext<Services | null>(null);

export function ServicesProvider({ services, children }: { services: Services; children: ReactNode }) {
  return <ServicesContext.Provider value={services}>{children}</ServicesContext.Provider>;
}

export function useServices(): Services {
  const ctx = useContext(ServicesContext);
  if (!ctx) throw new Error('useServices must be used inside <ServicesProvider>');
  return ctx;
}

export function useClient(): OrangeClient {
  return useServices().client;
}
