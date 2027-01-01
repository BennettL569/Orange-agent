import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { EVENT_SOURCE_CLOSED, subscribeEvents, type EventSourceLike } from '../src/sse';
import type { OrangeEvent } from '../src/types';

class FakeEventSource implements EventSourceLike {
  static instances: FakeEventSource[] = [];
  readyState = 0;
  onopen: ((ev: Event) => unknown) | null = null;
  onerror: ((ev: Event) => unknown) | null = null;
  listeners = new Map<string, ((ev: MessageEvent) => void)[]>();
  closed = false;

  constructor(
    readonly url: string,
    readonly init: { withCredentials: boolean },
  ) {
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: (ev: MessageEvent) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  close() {
    this.closed = true;
    this.readyState = EVENT_SOURCE_CLOSED;
  }

  open() {
    this.readyState = 1;
    this.onopen?.(new Event('open'));
  }

  emit(event: Partial<OrangeEvent> & { type: string; seq: number }) {
    const ev = new MessageEvent(event.type, { data: JSON.stringify(event), lastEventId: String(event.seq) });
    for (const l of this.listeners.get(event.type) ?? []) l(ev);
  }

  fail(fatal: boolean) {
    this.readyState = fatal ? EVENT_SOURCE_CLOSED : 0;
    this.onerror?.(new Event('error'));
  }
}

const factory = (url: string, init: { withCredentials: boolean }) => new FakeEventSource(url, init);

describe('subscribeEvents', () => {
  beforeEach(() => {
    FakeEventSource.instances = [];
    vi.useFakeTimers();
  });
  afterEach(() => vi.useRealTimers());

  it('connects to the workspace stream and delivers named events', () => {
    const seen: OrangeEvent[] = [];
    const states: string[] = [];
    const sub = subscribeEvents('ws-1', (e) => seen.push(e), {
      eventSource: factory,
      onStateChange: (s) => states.push(s),
    });
    const es = FakeEventSource.instances[0]!;
    expect(es.url).toBe('/api/workspaces/ws-1/events');
    expect(es.init.withCredentials).toBe(true);
    es.open();
    es.emit({ type: 'point.created', seq: 1, subject: 'P0001' });
    es.emit({ type: 'job.progress', seq: 2, subject: 'J0001' });
    expect(seen.map((e) => e.type)).toEqual(['point.created', 'job.progress']);
    expect(sub.lastSeq).toBe(2);
    expect(states).toEqual(['connecting', 'open']);
    sub.close();
    expect(es.closed).toBe(true);
    expect(sub.state).toBe('closed');
  });

  it('starts from ?since= when given', () => {
    subscribeEvents('ws-1', () => {}, { eventSource: factory, since: 41 });
    expect(FakeEventSource.instances[0]!.url).toBe('/api/workspaces/ws-1/events?since=41');
  });

  it('lets the browser retry natively (Last-Event-ID) on transient errors', () => {
    const sub = subscribeEvents('ws-1', () => {}, { eventSource: factory });
    const es = FakeEventSource.instances[0]!;
    es.open();
    es.emit({ type: 'point.created', seq: 5 });
    es.fail(false);
    expect(sub.state).toBe('reconnecting');
    vi.advanceTimersByTime(60_000);
    expect(FakeEventSource.instances).toHaveLength(1);
    es.open();
    expect(sub.state).toBe('open');
  });

  it('waits longer each time when nothing answers, and starts again with a short wait once something did', () => {
    const onFatalClose = vi.fn();
    const sub = subscribeEvents('ws-1', () => {}, { eventSource: factory, since: 7, onFatalClose });
    const all = FakeEventSource.instances;
    all[0]!.open();
    all[0]!.fail(false); // the connection is gone; the browser tries once more by itself
    vi.advanceTimersByTime(60_000);
    expect(all).toHaveLength(1);
    const waits: number[] = [];
    for (let n = 0; n < 6; n += 1) {
      all.at(-1)!.fail(false); // connection refused: the browser would go on every 3 s
      expect(all.at(-1)!.closed).toBe(true);
      const [before, from] = [all.length, Date.now()];
      while (all.length === before) vi.advanceTimersByTime(500);
      waits.push((Date.now() - from) / 1000);
    }
    expect(waits).toEqual([2, 4, 8, 16, 30, 30]);
    expect(onFatalClose).not.toHaveBeenCalled(); // no server refused anything
    expect(all.at(-1)!.url).toBe('/api/workspaces/ws-1/events?since=7');
    all.at(-1)!.open();
    expect(sub.state).toBe('open');
    all.at(-1)!.fail(true);
    const before = all.length;
    vi.advanceTimersByTime(1_000);
    expect(all).toHaveLength(before + 1);
    sub.close();
  });

  it('reopens with ?since=<last seq> after a fatal close and drops replayed events', () => {
    const seen: number[] = [];
    const sub = subscribeEvents('ws-1', (e) => seen.push(e.seq), {
      eventSource: factory,
      reconnectDelay: () => 500,
    });
    const first = FakeEventSource.instances[0]!;
    first.open();
    first.emit({ type: 'question.created', seq: 10 });
    first.emit({ type: 'question.answered', seq: 11 });
    first.fail(true);
    expect(sub.state).toBe('reconnecting');
    expect(FakeEventSource.instances).toHaveLength(1);
    vi.advanceTimersByTime(500);
    const second = FakeEventSource.instances[1]!;
    expect(second.url).toBe('/api/workspaces/ws-1/events?since=11');
    second.open();
    second.emit({ type: 'question.answered', seq: 11 }); // overlap
    second.emit({ type: 'budget.charged', seq: 12 });
    expect(seen).toEqual([10, 11, 12]);
    // events from the dead source are ignored
    first.emit({ type: 'budget.charged', seq: 13 });
    expect(seen).toEqual([10, 11, 12]);
    sub.close();
  });

  it('ignores malformed frames', () => {
    const onInvalidFrame = vi.fn();
    const seen: unknown[] = [];
    subscribeEvents('ws-1', (e) => seen.push(e), { eventSource: factory, onInvalidFrame });
    const es = FakeEventSource.instances[0]!;
    for (const l of es.listeners.get('message') ?? []) l(new MessageEvent('message', { data: 'not json' }));
    expect(onInvalidFrame).toHaveBeenCalledWith('not json');
    expect(seen).toEqual([]);
  });

  it('reports a seq gap (missed or unknown event types) after delivering the event', () => {
    const onGap = vi.fn();
    const seen: number[] = [];
    subscribeEvents('ws-1', (e) => seen.push(e.seq), { eventSource: factory, onGap });
    const es = FakeEventSource.instances[0]!;
    es.open();
    es.emit({ type: 'point.created', seq: 5 });
    es.emit({ type: 'point.updated', seq: 6 });
    expect(onGap).not.toHaveBeenCalled();
    es.emit({ type: 'point.scored', seq: 9 }); // 7 and 8 never arrived
    expect(seen).toEqual([5, 6, 9]);
    expect(onGap).toHaveBeenCalledWith('gap', { lastSeq: 6, seq: 9 });
  });

  it('asks for a resync when a stream re-opens without a known seq, and reports fatal closes', () => {
    const onGap = vi.fn();
    const onFatalClose = vi.fn();
    subscribeEvents('ws-1', () => {}, { eventSource: factory, onGap, onFatalClose, reconnectDelay: () => 100 });
    const first = FakeEventSource.instances[0]!;
    first.open();
    expect(onGap).not.toHaveBeenCalled(); // first open: nothing missed yet
    first.fail(true);
    expect(onFatalClose).toHaveBeenCalledTimes(1);
    vi.advanceTimersByTime(100);
    const second = FakeEventSource.instances[1]!;
    expect(second.url).toBe('/api/workspaces/ws-1/events');
    second.open();
    expect(onGap).toHaveBeenCalledWith('reopen', { lastSeq: undefined });
  });

  it('does not ask for a resync on re-open when it can resume from a seq', () => {
    const onGap = vi.fn();
    subscribeEvents('ws-1', () => {}, { eventSource: factory, onGap, since: 40 });
    const es = FakeEventSource.instances[0]!;
    es.open();
    es.fail(false);
    es.open(); // native retry with Last-Event-ID
    expect(onGap).not.toHaveBeenCalled();
  });

  it('reconnects with ?since=<last seq> when the server ends the stream and the native retry fails (CLOSED)', () => {
    const seen: OrangeEvent[] = [];
    const states: string[] = [];
    const onFatalClose = vi.fn();
    const onGap = vi.fn();
    const sub = subscribeEvents('ws-1', (e) => seen.push(e), {
      eventSource: factory,
      reconnectDelay: () => 250,
      onStateChange: (s) => states.push(s),
      onFatalClose,
      onGap,
    });
    const first = FakeEventSource.instances[0]!;
    first.open();
    first.emit({ type: 'point.created', seq: 20, subject: 'P0001' });

    // Server ends the stream normally (e.g. workspace closed for cache move / rollback):
    // EventSource fires error with readyState CONNECTING and retries natively with Last-Event-ID.
    first.fail(false);
    expect(sub.state).toBe('reconnecting');
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(onFatalClose).not.toHaveBeenCalled();

    // Native retry receives 503 workspace.busy: EventSource gives up (readyState CLOSED).
    first.fail(true);
    expect(sub.state).toBe('reconnecting');
    expect(onFatalClose).toHaveBeenCalledTimes(1);
    expect(first.closed).toBe(true);

    // Client takes over after back-off and opens a fresh stream from the last seen seq.
    vi.advanceTimersByTime(250);
    expect(FakeEventSource.instances).toHaveLength(2);
    const second = FakeEventSource.instances[1]!;
    expect(second.url).toBe('/api/workspaces/ws-1/events?since=20');

    second.open();
    expect(sub.state).toBe('open');
    second.emit({ type: 'workspace.rolled_back', seq: 21, subject: 'ws-1' });
    expect(seen.map((e) => [e.type, e.seq])).toEqual([
      ['point.created', 20],
      ['workspace.rolled_back', 21],
    ]);
    expect(sub.lastSeq).toBe(21);
    expect(onGap).not.toHaveBeenCalled();
    expect(states).toEqual(['connecting', 'open', 'reconnecting', 'open']);
    sub.close();
  });
});
