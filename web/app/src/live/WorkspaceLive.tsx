import { createContext, useContext, useEffect, useState, useSyncExternalStore, type ReactNode } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { isApiError, subscribeEvents, type ConnectionState, type WorkspaceId, type WorkspaceSummary } from '@orange/sdk';
import { useSummary } from '../api/hooks';
import { qk } from '../api/keys';
import { authStore } from '../auth/authStore';
import { useT } from '../i18n/useT';
import { useServices } from '../services';
import { applyEvent } from './applyEvent';

const LiveContext = createContext<ConnectionState>('closed');

/**
 * One SSE subscription per open workspace; events invalidate / patch React Query caches.
 *
 * - The stream starts at the summary's `last_seq` (`?since=`), so events committed between the REST
 *   snapshot and the stream opening are replayed; without a `last_seq` the first open refetches.
 * - A seq gap (missed or unknown event type) or a re-open without a known seq refetches the workspace.
 * - When the browser closes the stream (EventSource hides the status) refetching the summary probes
 *   both an expired session (401 → auth gate) and a removed / missing workspace (404 → layout panel).
 * - While the session has ended the page is still there, and no stream is open; the next sign-in opens one.
 */
export function WorkspaceLive({ ws, children }: { ws: WorkspaceId; children: ReactNode }) {
  const { client, eventSource } = useServices();
  const qc = useQueryClient();
  const [state, setState] = useState<ConnectionState>('connecting');
  const summary = useSummary(ws);
  const notFound = summary.isError && isApiError(summary.error) && summary.error.code === 'workspace.not_found';
  const session = useSyncExternalStore(authStore.subscribe, () => (authStore.unauthorized ? null : authStore.session));
  // answered once, with data or an error: a summary that is asked for again must not open another stream at once
  const ready = summary.isFetched && !notFound && session !== null;

  useEffect(() => {
    if (!ready) return;
    const lastSeq = qc.getQueryData<WorkspaceSummary>(qk.summary(ws))?.last_seq;
    const since = typeof lastSeq === 'number' ? lastSeq : undefined;
    const resync = () => void qc.invalidateQueries({ queryKey: qk.ws(ws) });
    let first = true;
    let sub: ReturnType<typeof subscribeEvents> | undefined;
    try {
      sub = subscribeEvents(ws, (event) => applyEvent(qc, ws, event), {
        baseUrl: client.baseUrl,
        eventSource,
        since,
        onStateChange: (next) => {
          setState(next);
          if (next === 'open' && first) {
            first = false;
            if (since === undefined) resync();
          }
        },
        onGap: resync,
        onFatalClose: () => {
          void qc.refetchQueries({ queryKey: qk.summary(ws) });
        },
      });
    } catch {
      setState('closed');
    }
    return () => sub?.close();
  }, [ws, ready, client, eventSource, qc, session]);

  return <LiveContext.Provider value={state}>{children}</LiveContext.Provider>;
}

export function useLiveState(): ConnectionState {
  return useContext(LiveContext);
}

const DOT: Record<ConnectionState, string> = {
  open: 'bg-emerald-500',
  connecting: 'bg-amber-400 animate-pulse',
  reconnecting: 'bg-amber-500 animate-pulse',
  closed: 'bg-stone-400',
};

export function ConnectionIndicator() {
  const state = useLiveState();
  const { t } = useT();
  const text = t(`web.live.${state}`);
  return (
    <span className="inline-flex items-center gap-1.5 text-xs muted" role="status" title={text} data-state={state}>
      <span className={`inline-block h-2 w-2 rounded-full ${DOT[state]}`} aria-hidden="true" />
      <span className="hidden sm:inline">{text}</span>
      <span className="sr-only sm:hidden">{text}</span>
    </span>
  );
}
