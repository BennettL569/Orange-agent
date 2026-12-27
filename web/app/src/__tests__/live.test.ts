import { QueryClient } from '@tanstack/react-query';
import { describe, expect, it, vi } from 'vitest';
import type { Job, OrangeEvent } from '@orange/sdk';
import { qk } from '../api/keys';
import { applyEvent, readProgressEvent } from '../live/applyEvent';

const ev = (type: string, subject: string | null, data: Record<string, unknown> = {}): OrangeEvent => ({
  v: 1,
  seq: 1,
  id: 'evt_1',
  ts: '2026-11-27T12:00:00Z',
  type,
  actor: { kind: 'agent', id: 'explorer' },
  subject,
  data,
});

describe('applyEvent', () => {
  it.each([
    ['point.transitioned', 'P0001', [qk.points('w'), qk.summary('w')]],
    ['question.created', 'Q0009', [qk.questions('w'), qk.summary('w'), qk.points('w')]],
    ['job.completed', 'J0001', [qk.jobs('w'), qk.summary('w'), qk.report('w', 'J0001')]],
    ['budget.charged', null, [qk.budget('w'), qk.summary('w')]],
    ['direction.set', null, [qk.direction('w')]],
  ] as const)('%s invalidates the affected queries', (type, subject, keys) => {
    const qc = new QueryClient();
    const spy = vi.spyOn(qc, 'invalidateQueries');
    applyEvent(qc, 'w', ev(type, subject));
    const invalidated = spy.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey));
    for (const key of keys) expect(invalidated).toContain(JSON.stringify(key));
  });

  it('run events invalidate the points (voiding a run changes the evidence of a point)', () => {
    const qc = new QueryClient();
    const spy = vi.spyOn(qc, 'invalidateQueries');
    applyEvent(qc, 'w', ev('run.marked', 'R0001'));
    expect(spy).toHaveBeenCalledWith({ queryKey: qk.points('w') });
  });

  it('job.progress patches cached jobs in place without refetching', () => {
    const qc = new QueryClient();
    const job: Job = { id: 'J1', kind: 'explore', state: 'running', params: {}, progress: null, created_at: '2026-11-27T00:00:00Z' };
    qc.setQueryData(qk.job('w', 'J1'), job);
    qc.setQueryData(qk.jobList('w'), [job]);
    const spy = vi.spyOn(qc, 'invalidateQueries');
    applyEvent(qc, 'w', ev('job.progress', 'J1', { round: 2, max_rounds: 5, spent: 3 }));
    expect(qc.getQueryData<Job>(qk.job('w', 'J1'))?.progress).toMatchObject({ round: 2, max_rounds: 5, spent: 3, agents: [] });
    expect(qc.getQueryData<Job[]>(qk.jobList('w'))?.[0]?.progress?.round).toBe(2);
    expect(spy).not.toHaveBeenCalled();
  });

  // regression: a refetch started by job.state_changed landed after the progress patch and showed a
  // stale phase / activity / spend for minutes; the in-flight request is now re-issued
  it('job.progress invalidates only when a jobs request is in flight', () => {
    const qc = new QueryClient();
    const job: Job = { id: 'J9', kind: 'explore', state: 'running', params: {}, progress: null, created_at: '2026-11-27T00:00:00Z' };
    qc.setQueryData(qk.job('w', 'J9'), job);
    const spy = vi.spyOn(qc, 'invalidateQueries');
    vi.spyOn(qc, 'isFetching').mockImplementation((filters) =>
      JSON.stringify(filters?.queryKey) === JSON.stringify(qk.jobs('w')) ? 1 : 0,
    );
    applyEvent(qc, 'w', ev('job.progress', 'J9', { round: 1 }));
    expect(spy.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey))).toEqual([JSON.stringify(qk.jobs('w'))]);
    expect(qc.getQueryData<Job>(qk.job('w', 'J9'))?.progress?.round).toBe(1);
  });

  it('reads both job.progress payload shapes', () => {
    expect(readProgressEvent({ progress: { round: 1 }, state: 'paused' })).toEqual({ progress: { round: 1 }, state: 'paused' });
    expect(readProgressEvent({ round: 3 })).toEqual({ progress: { round: 3 } });
  });
});

describe('applyEvent: dependencies core defines', () => {
  it.each([
    ['budget.charged', [qk.budget('w'), qk.summary('w'), qk.points('w')]], // cost_usd of the point
    ['config.changed', [qk.config('w'), qk.budget('w'), qk.summary('w'), qk.venues('w'), qk.dataflow('w'), qk.permissions('w')]],
    ['venue.targets_changed', [qk.venues('w'), qk.points('w'), qk.summary('w')]],
    ['point.venue_assessed', [qk.points('w'), qk.summary('w')]],
    ['workspace.rolled_back', [qk.ws('w'), qk.workspaces()]],
    ['workspace.imported', [qk.ws('w'), qk.workspaces()]],
    ['workspace.migrated', [qk.ws('w'), qk.workspaces()]],
  ] as const)('%s invalidates its dependants', (type, keys) => {
    const qc = new QueryClient();
    const spy = vi.spyOn(qc, 'invalidateQueries');
    applyEvent(qc, 'w', ev(type, null));
    const invalidated = spy.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey));
    for (const key of keys) expect(invalidated).toContain(JSON.stringify(key));
  });
});
