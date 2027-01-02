/**
 * Domain-event stream: `GET /api/workspaces/{ws}/events` (ARCHITECTURE.md §7).
 *
 * Frames are `id: <seq>\nevent: <type>\ndata: <event JSON>\n\n`. Resuming:
 *
 * - while the browser's EventSource reconnects by itself it sends `Last-Event-ID: <seq>` natively;
 * - when the EventSource gives up (readyState CLOSED: HTTP error, server restart refused, …), or its
 *   own reconnect failed as well (it would go on every few seconds for ever), this module opens a new
 *   one with `?since=<last seq>` after a back-off;
 * - events with `seq <= last seen seq` are dropped, so overlaps after a resume are harmless;
 * - a jump in `seq` (an event type we had no listener for, or frames lost while disconnected)
 *   and any re-open without a known seq call `onGap`, so the app can refetch everything.
 *
 * Because frames carry an `event:` name, EventSource only delivers them to listeners registered
 * for that exact name, so we register every type in {@link KNOWN_EVENT_TYPES} (plus `message`
 * for unnamed frames). Pass `eventTypes` to add more.
 */

import { buildUrl, DEFAULT_BASE_URL } from './client';
import { KNOWN_EVENT_TYPES, type OrangeEvent, type WorkspaceId } from './types';

export type ConnectionState = 'connecting' | 'open' | 'reconnecting' | 'closed';

/** The subset of the DOM `EventSource` we use (lets tests and the mock layer substitute it). */
export interface EventSourceLike {
  readonly readyState: number;
  readonly url: string;
  onopen: ((ev: Event) => unknown) | null;
  onerror: ((ev: Event) => unknown) | null;
  addEventListener(type: string, listener: (ev: MessageEvent) => void): void;
  close(): void;
}

export type EventSourceFactory = (url: string, init: { withCredentials: boolean }) => EventSourceLike;

export const EVENT_SOURCE_CLOSED = 2;

export interface SubscribeOptions {
  baseUrl?: string;
  /** Resume after this seq on the first connection (`?since=`). */
  since?: number;
  /** Additional `event:` names to listen for. */
  eventTypes?: readonly string[];
  /** EventSource constructor replacement (mock layer / tests). */
  eventSource?: EventSourceFactory;
  onStateChange?: (state: ConnectionState) => void;
  /** Called for frames whose data is not a valid event (logged, never thrown). */
  onInvalidFrame?: (raw: string) => void;
  /** Back-off before re-opening a closed stream; default 1 s, 2 s, 4 s … capped at 30 s. */
  reconnectDelay?: (attempt: number) => number;
  /**
   * Events may have been missed: `gap` = an event arrived with `seq > last + 1`; `reopen` = the
   * stream re-opened while no seq was known (nothing to resume from). Refetch on either.
   */
  onGap?: (reason: 'gap' | 'reopen', info: { lastSeq: number | undefined; seq?: number }) => void;
  /**
   * The browser closed the stream (readyState CLOSED: HTTP error such as 401, server gone). Called
   * before the back-off reconnect; the app can probe an authenticated endpoint to detect 401s,
   * which EventSource does not expose.
   */
  onFatalClose?: () => void;
}

export interface Subscription {
  close(): void;
  readonly lastSeq: number | undefined;
  readonly state: ConnectionState;
}

const defaultFactory: EventSourceFactory = (url, init) => {
  if (typeof globalThis.EventSource !== 'function') {
    throw new Error('EventSource is not available in this environment');
  }
  return new globalThis.EventSource(url, init);
};

const defaultDelay = (attempt: number) => Math.min(30_000, 1000 * 2 ** Math.max(0, attempt - 1));

export function eventsUrl(baseUrl: string, ws: WorkspaceId, since?: number): string {
  return buildUrl(baseUrl, `/workspaces/${encodeURIComponent(ws)}/events`, since !== undefined ? { since } : undefined);
}

export function subscribeEvents(
  ws: WorkspaceId,
  onEvent: (event: OrangeEvent) => void,
  options: SubscribeOptions = {},
): Subscription {
  const baseUrl = options.baseUrl ?? DEFAULT_BASE_URL;
  const factory = options.eventSource ?? defaultFactory;
  const delay = options.reconnectDelay ?? defaultDelay;
  const types = Array.from(new Set(['message', ...KNOWN_EVENT_TYPES, ...(options.eventTypes ?? [])]));

  let lastSeq: number | undefined = options.since;
  let state: ConnectionState = 'connecting';
  let source: EventSourceLike | null = null;
  let timer: ReturnType<typeof setTimeout> | undefined;
  let attempt = 0;
  let closed = false;

  const setState = (next: ConnectionState) => {
    if (state === next) return;
    state = next;
    options.onStateChange?.(next);
  };

  const handle = (es: EventSourceLike, ev: MessageEvent) => {
    if (closed || source !== es) return; // late frame from a replaced source
    const raw = typeof ev.data === 'string' ? ev.data : '';
    let event: OrangeEvent;
    try {
      event = JSON.parse(raw) as OrangeEvent;
    } catch {
      options.onInvalidFrame?.(raw);
      return;
    }
    if (typeof event !== 'object' || event === null || typeof event.type !== 'string') {
      options.onInvalidFrame?.(raw);
      return;
    }
    const seq = typeof event.seq === 'number' ? event.seq : Number(ev.lastEventId || Number.NaN);
    let gapFrom: number | undefined;
    if (Number.isFinite(seq)) {
      if (lastSeq !== undefined && seq <= lastSeq) return; // replayed after a resume
      if (lastSeq !== undefined && seq > lastSeq + 1) gapFrom = lastSeq;
      lastSeq = seq;
    }
    onEvent(event);
    if (gapFrom !== undefined) options.onGap?.('gap', { lastSeq: gapFrom, seq });
  };

  let opened = false;

  const connect = () => {
    if (closed) return;
    const es = factory(eventsUrl(baseUrl, ws, lastSeq), { withCredentials: true });
    source = es;
    const listener = (ev: MessageEvent) => handle(es, ev);
    for (const type of types) es.addEventListener(type, listener);
    es.onopen = () => {
      if (closed || source !== es) return;
      attempt = 0;
      setState('open');
      // A re-open (native retry or ours) without a known seq cannot resume: refetch.
      if (opened && lastSeq === undefined) options.onGap?.('reopen', { lastSeq });
      opened = true;
    };
    es.onerror = () => {
      if (closed || source !== es) return;
      const gaveUp = es.readyState === EVENT_SOURCE_CLOSED;
      attempt += 1;
      setState('reconnecting');
      // Native retry in progress; it sends Last-Event-ID itself.
      if (!gaveUp && attempt === 1) return;
      // The browser gave up, or its retry failed; reopen ourselves with ?since=<last seq>.
      es.close();
      source = null;
      if (gaveUp) options.onFatalClose?.();
      timer = setTimeout(connect, delay(attempt));
    };
  };

  options.onStateChange?.(state);
  connect();

  return {
    close() {
      closed = true;
      if (timer !== undefined) clearTimeout(timer);
      source?.close();
      source = null;
      setState('closed');
    },
    get lastSeq() {
      return lastSeq;
    },
    get state() {
      return state;
    },
  };
}
