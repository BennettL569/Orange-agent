import { describe, expect, it, vi } from 'vitest';
import { ApiError, CLIENT_HEADER, createClient, type FetchLike } from '../src/client';
import { stripOptionNumber, toPointRow } from '../src/normalize';

interface Call {
  url: string;
  init: RequestInit;
}

function recorder(respond: (call: Call) => Response) {
  const calls: Call[] = [];
  const fetch: FetchLike = async (url, init) => {
    const call = { url, init };
    calls.push(call);
    return respond(call);
  };
  return { calls, fetch };
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

const header = (init: RequestInit, name: string) => new Headers(init.headers).get(name);

describe('client', () => {
  it('prefixes /api, sends same-origin credentials and no client header on GET', async () => {
    const { calls, fetch } = recorder(() => json({ items: [{ id: 'w1', name: 'A', path: '/a' }] }));
    const client = createClient({ fetch });
    const list = await client.listWorkspaces();
    expect(list).toEqual([{ id: 'w1', name: 'A', path: '/a' }]);
    expect(calls[0]!.url).toBe('/api/workspaces');
    expect(calls[0]!.init.method).toBe('GET');
    expect(calls[0]!.init.credentials).toBe('same-origin');
    expect(header(calls[0]!.init, CLIENT_HEADER)).toBeNull();
  });

  it('accepts a bare array for list endpoints', async () => {
    const { fetch } = recorder(() => json([{ id: 'Q0001' }]));
    const client = createClient({ fetch });
    expect(await client.listQuestions('w1')).toEqual([{ id: 'Q0001' }]);
  });

  it.each([
    ['POST', (c: ReturnType<typeof createClient>) => c.pointAction('w1', 'P0001', 'verify', { revision: 3 })],
    ['PUT', (c: ReturnType<typeof createClient>) => c.putDirection('w1', { text: 'x', revision: 1 })],
    ['PATCH', (c: ReturnType<typeof createClient>) => c.patchConfig('w1', { budget: { project_limit: 10 } })],
  ] as const)('adds X-Orange-Client: web and a JSON body on %s', async (method, call) => {
    const { calls, fetch } = recorder(() => json({}));
    await call(createClient({ fetch }));
    const { init } = calls[0]!;
    expect(init.method).toBe(method);
    expect(header(init, CLIENT_HEADER)).toBe('web');
    expect(header(init, 'Content-Type')).toBe('application/json');
    expect(init.credentials).toBe('same-origin');
  });

  it('sends revision in the point action body', async () => {
    const { calls, fetch } = recorder(() => json({ id: 'P0001' }));
    await createClient({ fetch }).pointAction('w 1', 'P0001', 'archive', { revision: 7 });
    expect(calls[0]!.url).toBe('/api/workspaces/w%201/points/P0001/archive');
    expect(JSON.parse(calls[0]!.init.body as string)).toEqual({ revision: 7 });
  });

  it('turns the error envelope into a typed ApiError', async () => {
    const { fetch } = recorder(() =>
      json({ error: { code: 'conflict', message: 'revision mismatch', details: { expected: 3, actual: 4 } } }, 409),
    );
    const err = await createClient({ fetch })
      .pointAction('w1', 'P0001', 'verify', { revision: 3 })
      .catch((e: unknown) => e);
    expect(err).toBeInstanceOf(ApiError);
    const apiErr = err as ApiError;
    expect(apiErr.status).toBe(409);
    expect(apiErr.code).toBe('conflict');
    expect(apiErr.message).toBe('revision mismatch');
    expect(apiErr.details).toEqual({ expected: 3, actual: 4 });
    expect(apiErr.isConflict).toBe(true);
  });

  it('maps non-envelope errors to a status-based code', async () => {
    const { fetch } = recorder(() => new Response('upstream exploded', { status: 502 }));
    const err = (await createClient({ fetch }).getWorkspace('w1').catch((e: unknown) => e)) as ApiError;
    expect(err.code).toBe('http_502');
    expect(err.message).toBe('upstream exploded');

    const { fetch: f2 } = recorder(() => json({ detail: 'Conversation not found.' }, 404));
    const err2 = (await createClient({ fetch: f2 }).getWorkspace('w1').catch((e: unknown) => e)) as ApiError;
    expect(err2.code).toBe('not_found');
    expect(err2.message).toBe('Conversation not found.');
  });

  it('reports network failures as status 0 and calls onUnauthorized for 401', async () => {
    const failing: FetchLike = async () => {
      throw new TypeError('Failed to fetch');
    };
    const err = (await createClient({ fetch: failing }).version().catch((e: unknown) => e)) as ApiError;
    expect(err.isNetwork).toBe(true);
    expect(err.code).toBe('network');

    const onUnauthorized = vi.fn();
    const { fetch } = recorder(() => json({ error: { code: 'auth.required', message: 'no session' } }, 401));
    const err401 = (await createClient({ fetch, onUnauthorized }).getWorkspace('w1').catch((e: unknown) => e)) as ApiError;
    expect(err401.isUnauthorized).toBe(true);
    expect(onUnauthorized).toHaveBeenCalledWith(err401);
  });

  it('reads markdown reports as text or {markdown}', async () => {
    const { fetch } = recorder(
      () => new Response('# Report', { status: 200, headers: { 'Content-Type': 'text/markdown; charset=utf-8' } }),
    );
    expect(await createClient({ fetch }).getJobReport('w1', 'J0001')).toBe('# Report');
    const { fetch: f2 } = recorder(() => json({ markdown: '# JSON report' }));
    expect(await createClient({ fetch: f2 }).getJobReport('w1', 'J0001')).toBe('# JSON report');
  });

  it('encodes list filters as query parameters', async () => {
    const { calls, fetch } = recorder(() => json({ items: [] }));
    await createClient({ fetch }).listPoints('w1', { status: ['verified', 'selected'], origin: 'user', archived: false });
    expect(calls[0]!.url).toBe('/api/workspaces/w1/points?status=verified&status=selected&origin=user&archived=false');
  });

  it('treats only code "conflict" as a stale-revision conflict; other 409s keep their code and details', async () => {
    const { fetch } = recorder(() =>
      json(
        {
          error: {
            code: 'point.invalid_transition',
            message: "action 'verify' is not allowed (needs_input)",
            details: { status: 'unverified', action: 'verify', reason: 'needs_input' },
          },
        },
        409,
      ),
    );
    const err = (await createClient({ fetch })
      .pointAction('w1', 'P0003', 'verify', { revision: 2 })
      .catch((e: unknown) => e)) as ApiError;
    expect(err.status).toBe(409);
    expect(err.isConflict).toBe(false);
    expect(err.details.reason).toBe('needs_input');
    for (const code of ['question.not_open', 'models.provider_exists', 'job.already_running', 'workspace.already_exists']) {
      expect(new ApiError(409, code, 'x').isConflict).toBe(false);
    }
    expect(new ApiError(409, 'conflict', 'stale').isConflict).toBe(true);
  });

  it('normalises core PointSummary rows (flat flags, bare conclusion, primary_score, best_target)', async () => {
    const { fetch } = recorder(() =>
      json({
        items: [
          {
            id: 'P0007',
            slug: 'x',
            title: 'X',
            origin: 'agent',
            status: 'verified',
            conclusion: 'doable_with_gaps',
            primary_target: 'ccf-b',
            primary_score: 61.5,
            passes_gates: true,
            legacy_scores: true,
            best_target: 'cas-q2',
            best_level: 'meets',
            cost_usd: 1.5,
            pinned: false,
            needs_input: true,
            paused: false,
            failed: false,
            stale: true,
            revision: 4,
          },
        ],
      }),
    );
    const [row] = await createClient({ fetch }).listPoints('w1');
    expect(row).toMatchObject({
      id: 'P0007',
      conclusion: 'doable_with_gaps',
      composite: 61.5,
      primary_target: 'ccf-b',
      best: { target_id: 'cas-q2', level: 'meets' },
      legacy_scores: true,
      flags: { needs_input: true, paused: false, failed: false, stale: true },
      revision: 4,
    });
  });

  it('normalises point details: actor objects, Resources, CardConclusion; tolerates legacy shapes', async () => {
    const legacy = {
      id: 'P0001',
      title: 'T',
      origin: 'agent',
      status: 'verified',
      resources: '1 GPU',
      conclusion: { value: 'recommend', reason: 'Good.', next_step: 'Do it.' },
      history: [{ from: null, to: 'candidate', action: 'create', actor: 'agent:explorer.gap', ts: '2026-11-25T21:14:00Z' }],
      flags: { open_blocking_questions: ['Q0001'], paused: false, failed: false, stale: false },
    };
    const { fetch } = recorder(() => json(legacy));
    const p = await createClient({ fetch }).getPoint('w1', 'P0001');
    expect(p.resources).toEqual({ datasets: [], compute: '1 GPU', est_cost_cny: null });
    expect(p.history[0]!.actor).toEqual({ kind: 'agent', id: 'explorer.gap' });
    expect(p.conclusion).toMatchObject({ value: 'recommend', reason_key: '', note: 'Good. Do it.' });
    expect(p.flags.needs_input).toBe(true); // derived from open_blocking_questions
    expect(p.scores).toEqual({});
    expect(p.closest_work).toEqual([]);

    const core = {
      ...legacy,
      resources: { datasets: ['d'], compute: '2 GPU h', est_cost_cny: 12 },
      conclusion: { value: 'recommend', reason_key: 'points.reason.meets_target', next_step_key: 'points.next_step.start_work', args: { target: 'ccf-b' } },
      history: [{ from: 'verified', to: 'selected', action: 'select', actor: { kind: 'user', id: 'web' }, ts: '2026-11-26T00:00:00Z' }],
    };
    const { fetch: f2 } = recorder(() => json(core));
    const q = await createClient({ fetch: f2 }).getPoint('w1', 'P0001');
    expect(q.resources.datasets).toEqual(['d']);
    expect(q.conclusion).toMatchObject({ reason_key: 'points.reason.meets_target', args: { target: 'ccf-b' } });
    expect(q.history[0]!.actor).toEqual({ kind: 'user', id: 'web' });
  });

  it('marks a reasoning to-do item and normalises the new review fields', async () => {
    const { calls, fetch } = recorder(() =>
      json({
        id: 'P0011',
        title: 'T',
        origin: 'agent',
        status: 'verified',
        evidence_type: 'reasoning',
        open_fixes: 1,
        earlier_review_rule: false,
        reasoning_check: {
          rule: 'defects-1',
          outcome: 'passed',
          defects: [
            {
              id: 'D2',
              severity: 'fixable',
              kind: 'control',
              statement: 'Add a control.',
              proof: '',
              work_key: '',
              quote: '',
              repair: 'Repeat the comparison.',
              raised_by: ['claude'],
              note: '',
              check: null,
              state: 'todo',
              done: true,
            },
          ],
          counterexamples: [],
        },
      }),
    );
    const point = await createClient({ fetch }).markFix('w1', 'P0011', 'D2', { done: true, revision: 3 });
    expect(calls[0]!.url).toBe('/api/workspaces/w1/points/P0011/fixes/D2');
    expect(JSON.parse(calls[0]!.init.body as string)).toEqual({ done: true, revision: 3 });
    expect(point.open_fixes).toBe(1);
    expect(point.earlier_review_rule).toBe(false);
    expect(point.reasoning_check?.defects[0]).toMatchObject({ id: 'D2', state: 'todo', done: true });
  });

  it('sets a provider key with PUT /providers/{id}/key and the client header', async () => {
    const { calls, fetch } = recorder(() => json({ id: 'qwen', key_present: true }));
    await createClient({ fetch }).setProviderKey('qwen', { api_key: 'sk-1' });
    expect(calls[0]!.url).toBe('/api/providers/qwen/key');
    expect(calls[0]!.init.method).toBe('PUT');
    expect(header(calls[0]!.init, CLIENT_HEADER)).toBe('web');
  });

  it('previews evidence with dry_run and preserves revision and card_changed', async () => {
    const arm = { seeds: [1, 2, 3], n: 3, mean: 0.9, std: 0.01 };
    const evidence = {
      metric: 'acc', better: 'higher', runs: [], values: [], method: arm, baseline: arm,
      difference: 0.1, paired: true, stable: true, p_value: null, seeds: 3, e_score: 3,
      reason: 'stable', notes: [], rule_version: 'experiment-evidence-1', rigor: {},
      void_runs: [], card_changed: true, valid: false,
    };
    const { calls, fetch } = recorder((call) =>
      call.url.endsWith('/evidence')
        ? json({ dry_run: true, revision: 7, evidence, passes: false, status: { from: 'verified', to: 'verified' }, conclusion: { value: 'doable_with_gaps', reason_key: '', next_step_key: '', args: {} }, assessment: { targets: [], planned: false, reason: 'disabled' } })
        : json({ id: 'P0001', title: 'T', origin: 'agent', status: 'verified', experiment_evidence: evidence, ...(call.url.endsWith('P0001') ? { outdated_verdicts: ['tier/x', 3] } : {}) }),
    );
    const client = createClient({ fetch });
    const preview = await client.previewEvidence('w1', 'P0001', { metric: 'acc', better: 'higher', method: ['R0001'], baseline: ['R0002'] });
    expect(JSON.parse(calls[0]!.init.body as string)).toMatchObject({ dry_run: true, metric: 'acc' });
    expect(preview.revision).toBe(7);
    expect(preview.evidence.card_changed).toBe(true);
    const point = await client.getPoint('w1', 'P0001');
    expect(point.experiment_evidence?.card_changed).toBe(true);
    expect(point.experiment_evidence?.valid).toBe(false);
    expect(point.outdated_verdicts).toEqual(['tier/x']);
    // a verdict older than the evidence is never the best one of a row
    const fit = (target_id: string, level: string) => ({ target_id, level, confidence: 'high', gaps: [] });
    const row = (outdated_verdicts: string[]) =>
      toPointRow({ id: 'P0001', highest_target: null, venue_fit: [fit('a', 'meets'), fit('b', 'borderline')], outdated_verdicts }).best;
    expect(row([])).toEqual({ target_id: 'a', level: 'meets' });
    expect(row(['a'])).toEqual({ target_id: 'b', level: 'borderline' });
    expect(row(['a', 'b'])).toBeNull();
    expect((await client.getPoint('w1', 'P0002')).outdated_verdicts).toEqual([]); // older answers
  });

  it('reads, saves, locks and exports an experiment plan', async () => {
    const { calls, fetch } = recorder((call) => (call.url.includes('/export') ? new Response('# Plan') : json({ draft_seq: 4, plan_seq: 7 })));
    const client = createClient({ fetch });
    expect(await client.getPlan('w1', 'P 1', { version: 2 })).toMatchObject({ plan_seq: 7 });
    await client.savePlan('w1', 'P1', { plan: null, draft_seq: 3 });
    await client.lockPlan('w1', 'P1', { draft_seq: 4, plan_seq: 7, reason: 'more seeds' });
    await client.matchPlan('w1', 'P1', { values: { acc: 'not_measured' }, plan_seq: 7 });
    await client.judgePlan('w1', 'P1', { verdict: null });
    expect(await client.getPlanSheet('w1', 'P1', { draft: true, locale: 'zh-CN' })).toBe('# Plan');
    expect(calls.map((c) => `${c.init.method} ${c.url}`)).toEqual([
      'GET /api/workspaces/w1/points/P%201/plan?version=2',
      'PUT /api/workspaces/w1/points/P1/plan',
      'POST /api/workspaces/w1/points/P1/plan/lock',
      'POST /api/workspaces/w1/points/P1/plan/match',
      'POST /api/workspaces/w1/points/P1/plan/verdict',
      'GET /api/workspaces/w1/points/P1/plan/export?draft=true&locale=zh-CN',
    ]);
    expect(JSON.parse(calls[2]!.init.body as string)).toEqual({ draft_seq: 4, plan_seq: 7, reason: 'more seeds' });
    expect(client.planSheetUrl('w1', 'P1', { version: 1, locale: 'en' })).toBe('/api/workspaces/w1/points/P1/plan/export?version=1&locale=en');
  });

  it('keeps the reason and the block of an archived point, and sends both', async () => {
    const { calls, fetch } = recorder(() =>
      json({ id: 'P0007', title: 'T', origin: 'agent', status: 'archived', negative_memory: true, archive_reason: 'only a table', archived_from: 'candidate', archived_by_user: true, archive_reason_typed: true, note_withheld: true }),
    );
    const point = await createClient({ fetch }).pointAction('w1', 'P0007', 'archive', { revision: 3, reason: 'only a table', negative_memory: true });
    expect(point).toMatchObject({ negative_memory: true, archive_reason: 'only a table', archived_from: 'candidate', archived_by_user: true, archive_reason_typed: true, note_withheld: true });
    expect(JSON.parse(calls[0]!.init.body as string)).toEqual({ revision: 3, reason: 'only a table', negative_memory: true });
  });

  it('normalises can_revise on point detail and sends depth and revise in batchVerify', async () => {
    const { calls, fetch } = recorder((call) =>
      call.url.endsWith('/points:verify')
        ? json({ id: 'J0009', kind: 'verify', state: 'pending', params: { point_ids: ['P0007'], depth: 'deep', revise: true }, progress: null, created_at: '2026-12-27T00:00:00Z' }, 202)
        : call.url.endsWith('/P0007')
          ? json({ id: 'P0007', title: 'T', origin: 'agent', status: 'rejected', can_revise: true })
          : json({ id: 'P0001', title: 'T', origin: 'agent', status: 'verified' }),
    );
    const client = createClient({ fetch });
    expect((await client.getPoint('w1', 'P0007')).can_revise).toBe(true);
    expect((await client.getPoint('w1', 'P0001')).can_revise).toBe(false);
    await client.batchVerify('w1', ['P0007'], 'deep', true);
    expect(JSON.parse(calls[2]!.init.body as string)).toEqual({ ids: ['P0007'], depth: 'deep', revise: true });
  });

  it('normalises revision_pending from server list and detail responses without guessing', async () => {
    const { fetch } = recorder((call) =>
      call.url.endsWith('/points')
        ? json({ items: [{ id: 'P0005', title: 'R', origin: 'agent', status: 'rejected', revision_pending: true }] })
        : json({ id: 'P0005', title: 'R', origin: 'agent', status: 'rejected', revision_pending: true }),
    );
    const client = createClient({ fetch });
    const [row] = await client.listPoints('w1');
    expect(row?.revision_pending).toBe(true);
    expect((await client.getPoint('w1', 'P0005')).revision_pending).toBe(true);
    expect(toPointRow({ id: 'P0001', status: 'rejected' }).revision_pending).toBe(false);
  });
});

describe('stripOptionNumber', () => {
  it.each([
    ['1. Public NIMS data only', 'Public NIMS data only'],
    ['  2) Synthetic data', 'Synthetic data'],
    ['(3) Both', 'Both'],
    ['4、仅使用公开数据', '仅使用公开数据'],
    ['10. Tenth option', 'Tenth option'],
    ['1.5x faster solver', '1.5x faster solver'],
    ['3D meshes', '3D meshes'],
    ['2026 benchmarks', '2026 benchmarks'],
    ['1. ', '1.'],
    ['Plain option', 'Plain option'],
  ])('%j → %j', (input, expected) => {
    expect(stripOptionNumber(input)).toBe(expected);
  });
});
