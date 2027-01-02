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
    ['plan.locked', 'P0001', [qk.plans('w')]],
    ['run.imported', 'R0001', [qk.plans('w')]],
    ['point.edited', 'P0001', [qk.plans('w')]],
    ['venue.targets_changed', null, [qk.plans('w'), qk.papers('w')]],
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
    ['workspace.id_changed', [qk.ws('w'), qk.workspaces()]],
  ] as const)('%s invalidates its dependants', (type, keys) => {
    const qc = new QueryClient();
    const spy = vi.spyOn(qc, 'invalidateQueries');
    applyEvent(qc, 'w', ev(type, null));
    const invalidated = spy.mock.calls.map((c) => JSON.stringify(c[0]?.queryKey));
    for (const key of keys) expect(invalidated).toContain(JSON.stringify(key));
  });
});

describe('applyEvent: verify job lifecycle refreshes point details', () => {
  const verifyJob = (id = 'J0042'): Job => ({
    id,
    kind: 'verify',
    state: 'running',
    params: { point_ids: ['P0007'] },
    progress: null,
    created_at: '2026-12-27T12:00:00Z',
  });
  const exploreJob = (id = 'J0043'): Job => ({
    id,
    kind: 'explore',
    state: 'running',
    params: {},
    progress: null,
    created_at: '2026-12-27T12:00:00Z',
  });

  it.each([
    ['point.archived', 'P0001', { action: 'archive', from: 'candidate' }],
    ['point.note_withheld', 'P0001', { withheld: true }],
    ['config.changed', 'w', { changed: ['explore'], source: 'cli' }],
    ['workspace.judgement_claimed', 'w', { mine: true }],
  ] as const)('refreshes what the explorers are told on %s', (type, subject, data) => {
    const qc = new QueryClient();
    const spy = vi.spyOn(qc, 'invalidateQueries');
    applyEvent(qc, 'w', ev(type, subject, { ...data }));
    expect(spy).toHaveBeenCalledWith({ queryKey: qk.judgement('w') });
  });

  it.each(['point.rated', 'point.rating_skipped', 'point.updated', 'point.scored'])('%s does not change the card that is being rated blind', async (type) => {
    const qc = new QueryClient();
    qc.setQueryData(qk.nextRating('w'), { pid: 'P0001' });
    qc.setQueryData(qk.judgement('w'), {});
    applyEvent(qc, 'w', ev(type, 'P0001'));
    expect(qc.getQueryState(qk.judgement('w'))?.isInvalidated).toBe(true);
    expect(qc.getQueryState(qk.nextRating('w'))?.isInvalidated).toBe(false);
  });

  it('invalidates points on job.created for verify jobs, but not for other job kinds', () => {
    const qc = new QueryClient();
    const spy = vi.spyOn(qc, 'invalidateQueries');
    applyEvent(qc, 'w', ev('job.created', 'J0042', { display_id: 'J0042', kind: 'verify' }));
    expect(spy).toHaveBeenCalledWith({ queryKey: qk.points('w') });

    spy.mockClear();
    applyEvent(qc, 'w', ev('job.created', 'J0043', { display_id: 'J0043', kind: 'explore' }));
    expect(spy).not.toHaveBeenCalledWith({ queryKey: qk.points('w') });
  });

  it.each([
    ['job.state_changed', { from: 'running', to: 'completed' }],
    ['job.completed', {}],
    ['job.finished', {}],
    ['job.failed', { error: 'timeout' }],
    ['job.cancelled', {}],
  ] as const)('invalidates points on %s for a cached verify job, but not a cached explore job', (type, data) => {
    const qc = new QueryClient();
    qc.setQueryData(qk.job('w', 'J0042'), verifyJob('J0042'));
    qc.setQueryData(qk.job('w', 'J0043'), exploreJob('J0043'));
    const spy = vi.spyOn(qc, 'invalidateQueries');

    applyEvent(qc, 'w', ev(type, 'J0042', { ...data }));
    expect(spy).toHaveBeenCalledWith({ queryKey: qk.points('w') });

    spy.mockClear();
    applyEvent(qc, 'w', ev(type, 'J0043', { ...data }));
    expect(spy).not.toHaveBeenCalledWith({ queryKey: qk.points('w') });
  });

  it('recognizes verify jobs from summary.running_jobs, jobList, and earlier job.created events', () => {
    // summary.running_jobs
    const qc1 = new QueryClient();
    qc1.setQueryData(qk.summary('w'), { running_jobs: [verifyJob('J0050')] });
    const spy1 = vi.spyOn(qc1, 'invalidateQueries');
    applyEvent(qc1, 'w', ev('job.state_changed', 'J0050', { from: 'running', to: 'cancelled' }));
    expect(spy1).toHaveBeenCalledWith({ queryKey: qk.points('w') });

    // jobList
    const qc2 = new QueryClient();
    qc2.setQueryData(qk.jobList('w'), [verifyJob('J0051')]);
    const spy2 = vi.spyOn(qc2, 'invalidateQueries');
    applyEvent(qc2, 'w', ev('job.failed', 'J0051', { error: 'boom' }));
    expect(spy2).toHaveBeenCalledWith({ queryKey: qk.points('w') });

    // remembered from job.created before any refetch populated the job cache
    const qc3 = new QueryClient();
    applyEvent(qc3, 'w', ev('job.created', 'J0052', { display_id: 'J0052', kind: 'verify' }));
    applyEvent(qc3, 'w', ev('job.created', 'J0053', { display_id: 'J0053', kind: 'explore' }));
    const spy3 = vi.spyOn(qc3, 'invalidateQueries');
    applyEvent(qc3, 'w', ev('job.state_changed', 'J0052', { from: 'pending', to: 'failed' }));
    expect(spy3).toHaveBeenCalledWith({ queryKey: qk.points('w') });
    spy3.mockClear();
    applyEvent(qc3, 'w', ev('job.state_changed', 'J0053', { from: 'pending', to: 'failed' }));
    expect(spy3).not.toHaveBeenCalledWith({ queryKey: qk.points('w') });
  });

  it('does not invalidate points on job.progress or non-lifecycle verify job events', () => {
    const qc = new QueryClient();
    qc.setQueryData(qk.job('w', 'J0042'), verifyJob('J0042'));
    const spy = vi.spyOn(qc, 'invalidateQueries');

    applyEvent(qc, 'w', ev('job.progress', 'J0042', { progress: { phase: 'verifying' }, state: 'running' }));
    applyEvent(qc, 'w', ev('job.control_requested', 'J0042', { control: 'pause' }));
    applyEvent(qc, 'w', ev('job.workflow_attached', 'J0042', { workflow_id: 'wf-1' }));
    applyEvent(qc, 'w', ev('job.receipt_recorded', 'J0042', { passed: true }));

    expect(spy).not.toHaveBeenCalledWith({ queryKey: qk.points('w') });
  });
});
