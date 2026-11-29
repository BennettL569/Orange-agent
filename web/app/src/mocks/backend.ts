/**
 * In-browser mock of the Orange REST + SSE + AG-UI API, used by `pnpm dev:mock`
 * (`VITE_ORANGE_MOCK=1`) and by the tests. It follows the contract the UI expects (see
 * web/sdk/src/types.ts), keeps state in memory, enforces `revision` (409) and `X-Orange-Client`,
 * and pushes domain events to mock EventSources.
 */
import {
  ACTIVE_JOB_STATES,
  RESUMABLE_JOB_STATES,
  type AnswerRequest,
  type ChecklistEntry,
  type EventSourceFactory,
  type EventSourceLike,
  type FetchLike,
  type Job,
  type JobProgress,
  type OrangeEvent,
  type OrphanedJob,
  type PointAction,
  type PointActionRequest,
  type PointStatus,
  type PointSummary,
  type ProviderInfo,
  type ProviderKind,
  type ResearchPoint,
  type VenueLevel,
} from '@orange/sdk';
import * as fx from './fixtures';

export class MockEventSource implements EventSourceLike {
  readyState = 0;
  onopen: ((ev: Event) => unknown) | null = null;
  onerror: ((ev: Event) => unknown) | null = null;
  private listeners = new Map<string, ((ev: MessageEvent) => void)[]>();

  constructor(
    readonly url: string,
    private readonly registry: Set<MockEventSource>,
  ) {
    registry.add(this);
    setTimeout(() => {
      if (this.readyState === 2) return;
      this.readyState = 1;
      this.onopen?.(new Event('open'));
    }, 0);
  }

  addEventListener(type: string, listener: (ev: MessageEvent) => void): void {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  dispatch(event: OrangeEvent): void {
    if (this.readyState === 2) return;
    const ev = new MessageEvent(event.type, { data: JSON.stringify(event), lastEventId: String(event.seq) });
    for (const l of this.listeners.get(event.type) ?? []) l(ev);
  }

  close(): void {
    this.readyState = 2;
    this.registry.delete(this);
  }
}

export interface MockBackendOptions {
  /** Advance running jobs and emit `job.progress` every few seconds (dev mode). */
  simulate?: boolean;
  /** Artificial latency per request (ms). */
  latencyMs?: number;
}

export interface RecordedRequest {
  method: string;
  path: string;
  query: URLSearchParams;
  headers: Headers;
  body: unknown;
}

const clone = <T,>(v: T): T => structuredClone(v);

function createState() {
  return {
    workspaces: clone(fx.workspaces),
    points: clone(fx.points),
    questions: clone(fx.questions),
    jobs: clone(fx.jobs),
    reports: clone(fx.reports),
    direction: clone(fx.direction),
    budget: clone(fx.budget),
    config: clone(fx.config),
    venues: clone(fx.venues),
    providers: clone(fx.providers),
    models: clone(fx.models),
    routing: clone(fx.routing),
    apis: clone(fx.apis),
    appConfig: clone(fx.appConfig),
    compute: clone(fx.computeBackends),
    runs: clone(fx.runs),
    budgetReport: clone(fx.budgetReport),
    packs: [] as string[],
    archivedFrom: new Map<string, PointStatus>(),
  };
}
export type MockState = ReturnType<typeof createState>;

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const error = (status: number, code: string, message: string, details: Record<string, unknown> = {}) =>
  json({ error: { code, message, details } }, status);
const now = () => new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');

function deepMerge(target: Record<string, unknown>, patch: Record<string, unknown>): Record<string, unknown> {
  const out: Record<string, unknown> = { ...target };
  for (const [k, v] of Object.entries(patch)) {
    const cur = out[k];
    out[k] =
      v && typeof v === 'object' && !Array.isArray(v) && cur && typeof cur === 'object' && !Array.isArray(cur)
        ? deepMerge(cur as Record<string, unknown>, v as Record<string, unknown>)
        : v;
  }
  return out;
}

export function createMockBackend(options: MockBackendOptions = {}) {
  const state = createState();
  const sources = new Set<MockEventSource>();
  const requests: RecordedRequest[] = [];
  const failures: { method: string; path: RegExp; response: () => Response }[] = [];
  let seq = 100;
  /** Whether this browser holds a session cookie (`expired` codes model a fresh browser, `used` an already-signed-in one). */
  let session = true;
  /** `GET /jobs/orphaned` entries (add some with {@link addOrphan}). */
  const orphans: OrphanedJob[] = [];

  const emit = (type: string, subject: string | null, data: Record<string, unknown> = {}, actor: OrangeEvent['actor'] = { kind: 'system', id: 'mock' }): OrangeEvent => {
    seq += 1;
    const event: OrangeEvent = { v: 1, seq, id: `evt_mock_${seq}`, ts: now(), type, actor, subject, data };
    for (const s of sources) if (s.url.includes(`/workspaces/${encodeURIComponent(fx.WS_ID)}/events`)) s.dispatch(event);
    return event;
  };

  const nextId = (prefix: string, existing: { id: string }[]) => {
    const max = existing.reduce((m, e) => Math.max(m, Number(e.id.slice(1)) || 0), 0);
    return `${prefix}${String(max + 1).padStart(4, '0')}`;
  };

  const summary = () => {
    const counts: Partial<Record<PointStatus, number>> = {};
    for (const p of state.points) counts[p.status] = (counts[p.status] ?? 0) + 1;
    const open = state.questions.filter((q) => q.status === 'open');
    return {
      ...state.workspaces[0]!,
      agent_language: state.config.locale.agent_language,
      ui_locale: state.config.locale.ui_locale,
      counts_by_status: counts,
      open_questions: open.length,
      blocking_questions: open.filter((q) => q.blocking).length,
      running_jobs: state.jobs.filter((j) => ACTIVE_JOB_STATES.includes(j.state)),
      budget: state.budget,
      last_seq: seq,
    };
  };

  const WEB_USER = { kind: 'user', id: 'web' } as const;

  /** +1 revision; transitions also get a core-style history entry (pins / flags do not). */
  const touch = (p: ResearchPoint, transition?: { action: string; from: PointStatus; to: PointStatus }) => {
    p.revision += 1;
    p.updated_at = now();
    if (transition) p.history = [...p.history, { ...transition, actor: WEB_USER, reason: null, ts: p.updated_at }];
  };

  const LEVEL_RANK: Record<VenueLevel, number> = { meets: 3, borderline: 2, below: 1, out_of_scope: 0 };
  const PRIORITY_RANK: Record<string, number> = { primary: 0, secondary: 1, fallback: 2 };
  const targets = () => state.config.venues?.targets ?? [];
  const primaryTarget = (p: ResearchPoint) =>
    p.primary_venue ?? targets().find((x) => x.priority === 'primary')?.id ?? targets()[0]?.id ?? null;

  /** Core `PointService.summary()` (orange_core/points/service.py), as the real list endpoint returns it. */
  const summaryRow = (p: ResearchPoint): PointSummary => {
    const threshold = LEVEL_RANK[state.config.venues?.save_threshold ?? 'borderline'];
    const order = [...targets()].sort((a, b) => (PRIORITY_RANK[a.priority] ?? 3) - (PRIORITY_RANK[b.priority] ?? 3)).map((x) => x.id);
    const rank = (id: string) => (order.includes(id) ? order.indexOf(id) : order.length);
    const best = p.venue_fit
      .filter((v) => LEVEL_RANK[v.level] >= threshold)
      .sort((a, b) => LEVEL_RANK[b.level] - LEVEL_RANK[a.level] || rank(a.target_id) - rank(b.target_id))[0];
    const scored = (d: 'N' | 'F') => p.scores[d]?.value ?? null;
    return {
      id: p.id,
      slug: p.slug,
      title: p.title,
      origin: p.origin,
      status: p.status,
      stage: p.stage,
      evidence_type: p.evidence_type,
      conclusion: p.conclusion?.value ?? null,
      primary_target: primaryTarget(p),
      primary_score: p.composite ?? null,
      passes_gates: (scored('N') ?? -1) >= 2 && (scored('F') ?? -1) >= 2 && !['rejected', 'below_bar'].includes(p.status),
      legacy_scores: Boolean(p.legacy_scores),
      best_target: best?.target_id ?? null,
      best_level: best?.level ?? null,
      cost_usd: p.cost_usd,
      pinned: p.pinned,
      needs_input: p.flags.needs_input,
      paused: p.flags.paused,
      failed: p.flags.failed,
      stale: p.flags.stale,
      negative_memory: false,
      needs_human_review: Object.values(p.scores).some((d) => d?.needs_human_review),
      revision: p.revision,
      created_at: p.created_at,
      updated_at: p.updated_at,
    };
  };
  const detail = (p: ResearchPoint) => ({ ...p, primary_target: primaryTarget(p) });

  /** UI action → core state-machine action, per status (plan §5.2). */
  const VERIFY_ACTION: Partial<Record<PointStatus, string>> = { candidate: 'enqueue', unverified: 'request_verify', inconclusive: 'retry' };

  const pointAction = (p: ResearchPoint, action: PointAction, body: PointActionRequest): Response | null => {
    const from = p.status;
    const invalid = (reason: string) =>
      error(409, 'point.invalid_transition', `action '${action}' is not allowed for a point in status '${from}' (${reason})`, {
        status: from,
        action,
        reason,
      });
    const to = (status: PointStatus, coreAction: string) => {
      p.status = status;
      touch(p, { action: coreAction, from, to: status });
      emit('point.transitioned', p.id, { from, to: status, action: coreAction }, WEB_USER);
    };
    switch (action) {
      case 'verify': {
        if (from === 'queued' || from === 'verifying') return null; // returned unchanged
        const recheck = (from === 'verified' || from === 'below_bar' || from === 'rejected') && p.flags.stale;
        const core = recheck ? 'recheck' : VERIFY_ACTION[from];
        if (!core) return ['verified', 'below_bar', 'rejected'].includes(from) ? invalid('not_stale') : invalid('not_allowed');
        if (p.flags.needs_input) return invalid('needs_input');
        if (p.flags.paused) return invalid('paused');
        to('queued', core);
        return null;
      }
      case 'select':
        if (from !== 'verified') break;
        if (!body.direction_confirmed) return invalid('direction_not_confirmed');
        if (!body.primary_venue) return invalid('primary_venue_missing');
        p.primary_venue = body.primary_venue;
        to('selected', 'select');
        return null;
      case 'archive':
        if (from === 'archived') break;
        state.archivedFrom.set(p.id, from);
        to('archived', 'archive');
        return null;
      case 'restore':
        if (from !== 'archived') break;
        to(state.archivedFrom.get(p.id) ?? (p.origin === 'user' ? 'unverified' : 'candidate'), 'restore');
        return null;
      case 'pin':
      case 'unpin':
        p.pinned = action === 'pin';
        touch(p);
        emit(`point.${action}ned`, p.id, {}, WEB_USER);
        return null;
      case 'pause':
      case 'resume':
        p.flags = { ...p.flags, paused: action === 'pause' };
        touch(p);
        emit('point.flagged', p.id, { flag: 'paused', value: p.flags.paused }, WEB_USER);
        return null;
    }
    return invalid('not_allowed');
  };

  /** Analyze jobs started by PUT /direction that have not reported yet. */
  const pendingAnalyses: string[] = [];
  const CHECKS: [ChecklistEntry['item'], RegExp][] = [
    ['domain', /\S{4,}/],
    ['problem', /\b(problem|question|predict|estimat|detect|classif)/i],
    ['method', /\b(operator|network|model|method|learning|transformer)/i],
    ['data', /\b(data|dataset|benchmark|corpus)/i],
    ['metric', /\b(error|accuracy|metric|f1|l2|auc|rmse)/i],
    ['compute', /\b(gpu|cpu|compute|tpu)/i],
  ];
  /** Finish pending direction analyses: checklist from keywords, `direction.analyzed`, job completed. */
  const finishAnalyses = () => {
    for (const id of pendingAnalyses.splice(0)) {
      const job = state.jobs.find((j) => j.id === id);
      if (!job || job.state !== 'running') continue;
      const checklist = CHECKS.map(([item, re]) => ({ item, present: re.test(state.direction.text), value: null }));
      const missing = checklist.filter((c) => !c.present).length;
      state.direction = { ...state.direction, checklist, kind: missing >= 3 ? 'rough' : 'detailed' };
      job.state = 'completed';
      job.progress = job.progress ? { ...job.progress, phase: 'done', agents: [] } : null;
      emit('direction.analyzed', 'direction', { kind: missing >= 3 ? 'coarse' : 'detailed', missing: checklist.filter((c) => !c.present).map((c) => c.item), job_id: id });
      emit('job.state_changed', id, { from: 'running', to: 'completed' });
    }
  };

  const newJob = (kind: Job['kind'], params: Record<string, unknown>): Job => {
    const maxRounds = kind === 'explore' ? Number(params.max_rounds ?? 10) : 1;
    const job: Job = {
      id: nextId('J', state.jobs),
      kind,
      state: 'running',
      params,
      progress: {
        round: kind === 'explore' ? 1 : 0,
        max_rounds: maxRounds,
        phase: kind === 'scan' ? 'scanning' : kind === 'analyze' ? 'clarifying' : kind === 'verify' ? 'verifying' : 'exploring',
        agents:
          kind === 'explore'
            ? [{ role: 'explorer.gap', activity_key: 'starting', activity: 'Preparing the exploration window' }]
            : kind === 'analyze'
              ? [{ role: 'direction_clarifier', activity_key: 'clarifying', activity: 'Checking the direction against the clarification checklist' }]
              : [{ role: 'direction_clarifier', activity_key: 'scanning', activity: 'Scanning recent literature of the direction' }],
        points_added: 0,
        points_dropped: 0,
        spent: 0,
        budget: typeof params.budget === 'number' ? params.budget : null,
        open_questions: 0,
      },
      has_report: false,
      created_at: now(),
    };
    state.jobs.unshift(job);
    emit('job.created', job.id, { kind });
    return job;
  };

  // -- AG-UI chat (scripted) ---------------------------------------------------------------------
  const chat = (body: {
    threadId?: string;
    runId?: string;
    messages?: { role: string; content?: unknown; toolCallId?: string }[];
    resume?: { interruptId: string; status: string; payload?: { approved?: boolean } }[];
  }) => {
    const threadId = body.threadId ?? 'thread';
    const runId = body.runId ?? 'run';
    const msgs = body.messages ?? [];
    const last = msgs[msgs.length - 1];
    const events: Record<string, unknown>[] = [{ type: 'RUN_STARTED', threadId, runId }];
    let interrupt: Record<string, unknown> | null = null;
    const text = (id: string, content: string) => {
      events.push({ type: 'TEXT_MESSAGE_START', messageId: id, role: 'assistant' });
      for (const chunk of content.match(/.{1,24}(\s|$)/g) ?? [content]) events.push({ type: 'TEXT_MESSAGE_CONTENT', messageId: id, delta: chunk });
      events.push({ type: 'TEXT_MESSAGE_END', messageId: id });
    };
    const pending: string[] = [];
    const lastText = typeof last?.content === 'string' ? last.content : '';
    if (body.resume?.length) {
      // Tool approval answered (notes §6.2): run or refuse the tool.
      const approved = body.resume[0]?.payload?.approved === true;
      text(`m-${runId}-r`, approved ? 'Done — P0009 is archived. You can restore it from the board.' : 'Understood, I left P0009 as it is.');
    } else if (last?.role === 'tool') {
      text(`m-${runId}-a`, `Thanks — noted **${String(last.content)}**. I will focus the next exploration round on that and report back in the inbox.`);
    } else if (/\barchive\b/i.test(lastText)) {
      const m1 = `m-${runId}-1`;
      text(m1, 'P0009 is below the bar for every target. I can archive it.');
      const tc = `call-archive-${runId}`;
      events.push({ type: 'TOOL_CALL_START', toolCallId: tc, toolCallName: 'archive_point', parentMessageId: m1 });
      events.push({ type: 'TOOL_CALL_ARGS', toolCallId: tc, delta: '{"id":"P0009"}' });
      events.push({ type: 'TOOL_CALL_END', toolCallId: tc });
      interrupt = {
        id: `int-${tc}`,
        reason: 'tool_call',
        message: 'Approve archive_point({"id":"P0009"})?',
        toolCallId: tc,
        responseSchema: { type: 'object', properties: { approved: { type: 'boolean' } }, required: ['approved'] },
      };
    } else {
      const m1 = `m-${runId}-1`;
      text(m1, 'Let me look at the current research points first.');
      const tc = `call-list-${runId}`;
      events.push({ type: 'TOOL_CALL_START', toolCallId: tc, toolCallName: 'list_points', parentMessageId: m1 });
      events.push({ type: 'TOOL_CALL_ARGS', toolCallId: tc, delta: '{"status":"verified"}' });
      events.push({ type: 'TOOL_CALL_END', toolCallId: tc });
      events.push({ type: 'TOOL_CALL_RESULT', messageId: `m-${runId}-r`, toolCallId: tc, content: '[{"id":"P0001","title":"Physics-consistent neural operator…"}]', role: 'tool' });
      const m2 = `m-${runId}-2`;
      text(m2, 'P0001 is verified by reasoning only. Before I plan the next step I need one decision from you.');
      const ask = `call-ask-${runId}`;
      const args = JSON.stringify({
        questions: [
          {
            header: 'Next step',
            question: 'How should P0001 be strengthened?',
            options: [{ label: 'Run the 3-seed MVE', description: '≈2 GPU hours' }, { label: 'Deepen the literature check' }],
            multi_select: false,
          },
        ],
      });
      events.push({ type: 'TOOL_CALL_START', toolCallId: ask, toolCallName: 'ask_user_question', parentMessageId: m2 });
      events.push({ type: 'TOOL_CALL_ARGS', toolCallId: ask, delta: args });
      events.push({ type: 'TOOL_CALL_END', toolCallId: ask });
      pending.push(ask);
    }
    events.push({
      type: 'RUN_FINISHED',
      threadId,
      runId,
      outcome: interrupt
        ? { type: 'interrupt', interrupts: [interrupt] }
        : pending.length
          ? { type: 'success', pendingToolCallIds: pending }
          : { type: 'success' },
    });
    const encoder = new TextEncoder();
    const stream = new ReadableStream<Uint8Array>({
      start(controller) {
        for (const e of events) controller.enqueue(encoder.encode(`data: ${JSON.stringify({ ...e, timestamp: Date.now() })}\n\n`));
        controller.close();
      },
    });
    return new Response(stream, { status: 200, headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } });
  };

  // -- request router ------------------------------------------------------------------------------
  const handle = (method: string, path: string, query: URLSearchParams, body: unknown): Response => {
    const ws = `/workspaces/${fx.WS_ID}`;
    let m: RegExpMatchArray | null;

    if (path === '/version') return json({ name: 'orange', version: '0.1.0-mock', api_version: 1, min_client_version: '0.1.0' });
    if (path === '/auth/session' && method === 'POST') {
      const code = (body as { code?: string })?.code;
      if (code === 'expired' || code === 'used') {
        if (code === 'expired') session = false;
        return error(401, 'auth.invalid_code', 'The code was already used.');
      }
      session = true;
      return new Response(null, { status: 204 });
    }
    if (path === '/auth/session' && method === 'DELETE') {
      session = false;
      return new Response(null, { status: 204 });
    }
    if (!session) return error(401, 'auth.required', 'No session');
    if (path === '/jobs/orphaned' && method === 'GET') return json({ items: orphans });
    if ((m = path.match(/^\/jobs\/orphaned\/([^/]+)\/([^/]+)\/(resume|abandon)$/)) && method === 'POST') {
      const entry = orphans.find((o) => o.workspace_id === decodeURIComponent(m![1]!) && o.job_id === decodeURIComponent(m![2]!));
      if (!entry) return error(404, 'jobs.orphan_not_found', 'No interrupted job with this id is waiting for a decision.');
      entry.decision = m[3] as 'resume' | 'abandon';
      return json(entry);
    }
    if (path === '/workspaces' && method === 'GET') return json({ items: state.workspaces });
    if (path === '/workspaces' && method === 'POST') return json(state.workspaces[0]);
    if (path === '/config' && method === 'GET') return json(state.appConfig);
    if (path === '/config' && method === 'PATCH') {
      state.appConfig = deepMerge(state.appConfig as never, body as Record<string, unknown>) as never;
      return json(state.appConfig);
    }
    if (path === '/models' && method === 'GET') return json({ items: state.models });
    if (path === '/models/routing' && method === 'GET') return json(state.routing);
    if (path === '/models/routing' && method === 'PUT') {
      const b = body as { scope: 'app' | 'project'; roles: Record<string, string | null> };
      for (const [role, model] of Object.entries(b.roles)) {
        const r = state.routing.roles.find((x) => x.role === role);
        if (!r) continue;
        r[b.scope] = model;
        r.model = r.project ?? r.app ?? null;
        r.source = r.project ? 'project' : r.app ? 'app' : 'unset';
      }
      emit('config.changed', null, { keys: ['models.roles'] });
      return json(state.routing);
    }
    if (path === '/providers' && method === 'GET') return json({ items: state.providers });
    if (path === '/providers' && method === 'POST') {
      const b = body as { id: string; label?: string; kind: ProviderKind; base_url?: string; region?: 'cn' | 'intl'; api_key?: string };
      if (state.providers.some((p) => p.id === b.id)) {
        return error(409, 'models.provider_exists', `provider ${b.id} already exists`, { provider: b.id });
      }
      // The key itself is deliberately not stored anywhere in the mock either.
      const loopback = b.base_url ? ['localhost', '127.0.0.1', '[::1]'].includes(new URL(b.base_url).hostname) : false;
      const thisMachine = b.kind === 'local' && (!b.base_url || loopback);
      const p: ProviderInfo = {
        id: b.id,
        label: b.label ?? b.id,
        kind: b.kind,
        base_url: b.base_url ?? null,
        configured: true,
        key_present: Boolean(b.api_key),
        enabled: true,
        region: b.region ?? null,
        locality: thisMachine ? 'this_machine' : 'remote',
        local: thisMachine,
        // the server's rule, simplified: an own address that is not this computer (and not Gemini)
        can_self_host: Boolean(b.base_url) && b.kind !== 'gemini' && !thisMachine,
      };
      state.providers.push(p);
      return json(p, 201);
    }
    if ((m = path.match(/^\/providers\/([^/]+)\/key$/)) && method === 'PUT') {
      // Set / replace a key (also for built-in presets). The key itself is not stored by the mock.
      const p = state.providers.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'models.provider_not_found', 'There is no such provider.', { provider: decodeURIComponent(m[1]!) });
      if (!(body as { api_key?: string })?.api_key) return error(422, 'validation_failed', 'api_key is required.');
      p.key_present = true;
      return json(p);
    }
    if ((m = path.match(/^\/providers\/([^/]+)\/test$/)) && method === 'POST') {
      const p = state.providers.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'not_found', 'Unknown provider.');
      return json(p.key_present || p.kind === 'local' ? { ok: true, latency_ms: 240 } : { ok: false, message: 'No API key configured.', code: 'secrets.not_found' });
    }
    if (path === '/apis' && method === 'GET') return json({ items: state.apis });
    if (path === '/apis' && method === 'POST') {
      const b = body as { id: string; kind: string; api_key?: string; mailto?: string };
      const existing = state.apis.find((a) => a.id === b.id);
      const next = { ...(existing ?? { id: b.id, kind: b.kind, enabled: true, key_present: false }), configured: true, mailto: b.mailto ?? existing?.mailto ?? null, key_present: Boolean(b.api_key) || Boolean(existing?.key_present) };
      state.apis = [...state.apis.filter((a) => a.id !== b.id), next];
      return json(next);
    }
    if ((m = path.match(/^\/apis\/([^/]+)\/test$/)) && method === 'POST') return json({ ok: true, latency_ms: 180 });
    if ((m = path.match(/^\/providers\/([^/]+)\/self_hosted$/)) && method === 'PUT') {
      const p = state.providers.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'models.provider_not_found', 'There is no such provider.', { provider: decodeURIComponent(m[1]!) });
      const on = Boolean((body as { self_hosted?: boolean }).self_hosted);
      const host = p.base_url ? new URL(p.base_url).hostname : null;
      if (on && !p.can_self_host) {
        return error(422, 'models.self_hosted_invalid', 'cannot be marked as your own server', { provider: p.id, reason: 'vendor_host', host });
      }
      Object.assign(p, { self_hosted: on, self_hosted_issue: null, locality: on ? 'own_server' : 'remote', server_host: on ? host : null, local: on });
      return json(p);
    }

    // -- compute servers (no password / key fields; execution is planned) -------------------------
    if (path === '/compute/backends' && method === 'GET') {
      return json({ items: state.compute, kinds: [{ kind: 'local', builtin: true, available: true }, { kind: 'ssh', builtin: true, available: true }] });
    }
    if ((m = path.match(/^\/compute\/backends\/([^/]+)$/)) && method === 'PUT') {
      const id = decodeURIComponent(m[1]!);
      const b = body as Record<string, unknown> & { replace?: boolean };
      if (id === 'local') return error(422, 'compute.builtin_backend', '“local” is built in.', { backend: id });
      if (!b.host) return error(422, 'compute.invalid_backend', 'an ssh backend needs a host', { backend: id, field: 'host' });
      if (state.compute.some((x) => x.id === id) && b.replace === false) {
        return error(409, 'compute.backend_exists', `a compute server named ${id} already exists`, { backend: id });
      }
      const next = {
        id,
        kind: 'ssh',
        label: (b.label as string) ?? null,
        host: b.host as string,
        user: (b.user as string) ?? null,
        port: (b.port as number) ?? null,
        identity_file: (b.identity_file as string) ?? null,
        jump_host: (b.jump_host as string) ?? null,
        remote_workdir: (b.remote_workdir as string) ?? null,
        builtin: false,
        configured: true,
        execution: 'planned' as const,
        is_default: false,
      };
      state.compute = [...state.compute.filter((x) => x.id !== id), next];
      return json(next);
    }
    if ((m = path.match(/^\/compute\/backends\/([^/]+)$/)) && method === 'DELETE') {
      const id = decodeURIComponent(m[1]!);
      if (id === 'local') return error(422, 'compute.builtin_backend', '“local” is built in.', { backend: id });
      state.compute = state.compute.filter((x) => x.id !== id);
      return new Response(null, { status: 204 });
    }
    if ((m = path.match(/^\/compute\/backends\/([^/]+)\/test$/)) && method === 'POST') {
      const id = decodeURIComponent(m[1]!);
      const b = state.compute.find((x) => x.id === id);
      if (!b) return error(404, 'compute.backend_not_found', 'There is no such compute server.', { backend: id });
      if (b.builtin) {
        return json({ backend_id: id, kind: 'local', ok: true, reachable: true, latency_ms: 3, os: 'Darwin', arch: 'arm64', python: '3.12.7', cpus: 12, memory_gb: 36, gpus: [{ name: 'Apple M3 Pro GPU', vendor: 'apple', memory_mb: null }], warnings: [], details: {} });
      }
      if (b.host?.startsWith('new-')) {
        const target = b.user ? `${b.user}@${b.host}` : b.host;
        return json({ backend_id: id, kind: 'ssh', ok: false, reachable: false, code: 'compute.ssh_host_key_unknown', details: { backend: id, host: b.host, target, ssh_command: `ssh ${target}` } });
      }
      return json({ backend_id: id, kind: 'ssh', ok: true, reachable: true, latency_ms: 85, os: 'Linux', arch: 'x86_64', python: '3.11.9', cpus: 64, memory_gb: 503.5, gpus: [{ name: 'NVIDIA A100-SXM4-80GB', vendor: 'nvidia', memory_mb: 81920 }, { name: 'NVIDIA A100-SXM4-80GB', vendor: 'nvidia', memory_mb: 81920 }], warnings: [], details: {} });
    }

    if (!path.startsWith(ws)) {
      if (path.startsWith('/workspaces/')) return error(404, 'workspace.not_found', 'No Orange workspace was found there.');
      return error(404, 'not_found', `No mock route for ${method} ${path}`);
    }
    const sub = path.slice(ws.length);

    if (sub === '' && method === 'GET') return json(summary());
    if (sub === '/config' && method === 'GET') return json(state.config);
    if (sub === '/config' && method === 'PATCH') {
      state.config = deepMerge(state.config as never, body as Record<string, unknown>) as never;
      if (state.config.budget) {
        state.budget = { ...state.budget, currency: state.config.budget.currency, limit: state.config.budget.project_limit };
      }
      emit('config.changed', null, { keys: Object.keys(body as object) });
      return json(state.config);
    }
    if (sub === '/direction' && method === 'GET') return json(state.direction);
    if (sub === '/direction' && method === 'PUT') {
      const b = body as { text: string; revision: number };
      if (b.revision !== state.direction.revision) {
        return error(409, 'conflict', 'The direction was changed elsewhere.', { expected: b.revision, actual: state.direction.revision });
      }
      const changed = b.text !== state.direction.text;
      state.direction = { ...state.direction, text: b.text, revision: state.direction.revision + 1, updated_at: now() };
      emit('direction.set', null, {});
      // Contract (g): a changed text starts an analyze job; the checklist arrives with direction.analyzed.
      if (changed) {
        pendingAnalyses.push(newJob('analyze', {}).id);
        if (options.simulate) setTimeout(finishAnalyses, 2500);
      }
      return json(state.direction);
    }
    if (sub === '/direction/scan' && method === 'POST') return json(newJob('scan', {}), 202);
    if (sub === '/direction/subdirections' && method === 'POST') {
      const b = body as { selected: string[]; revision: number };
      if (b.revision !== state.direction.revision) {
        return error(409, 'conflict', 'The direction was changed elsewhere.', { expected: b.revision, actual: state.direction.revision });
      }
      state.direction = {
        ...state.direction,
        subdirections: (state.direction.subdirections ?? []).map((x) => ({ ...x, selected: b.selected.includes(x.id) })),
        revision: state.direction.revision + 1,
        updated_at: now(),
      };
      emit('direction.subdirections_selected', null, { selected: b.selected }, WEB_USER);
      return json(state.direction);
    }
    if (sub === '/runs' && method === 'GET') {
      const point = query.get('point');
      const mark = query.get('mark');
      const experiment = query.get('experiment');
      return json({
        items: state.runs.filter((r) => (!point || r.point_id === point) && (!mark || r.mark === mark) && (!experiment || r.experiment_id === experiment)),
      });
    }
    if (sub === '/venues' && method === 'GET') return json(state.venues);
    if (sub === '/budget' && method === 'GET') return json(state.budget);
    if (sub === '/budget/report' && method === 'GET') return json(state.budgetReport);
    if (sub === '/papers:pack' && method === 'POST') {
      const b = body as { points: string[]; zip?: boolean };
      const unknown = b.points.find((id) => !state.points.some((p) => p.id === id));
      if (unknown) return error(404, 'point.not_found', `research point ${unknown} does not exist`, { point_id: unknown });
      const name = `writing-pack-${b.points.join('-')}-20261128-120000${b.zip ? '.zip' : ''}`;
      state.packs.push(name);
      const warnings = b.points
        .map((id) => state.points.find((p) => p.id === id)!)
        .filter((p) => !['verified', 'selected', 'in_progress', 'completed'].includes(p.status))
        .map((p) => ({ code: 'point_not_verified', point_id: p.id, detail: p.status }));
      return json(
        {
          name,
          path: `/Users/demo/projects/neural-operators/papers/packs/${name}`,
          relative_path: `papers/packs/${name}`,
          zip: Boolean(b.zip),
          files: 12,
          bytes: 24576,
          in_workspace: true,
          download: b.zip ? `/api${ws}/papers/packs/${name}` : undefined,
          manifest: {
            format: 'orange-writing-pack',
            version: 1,
            points: b.points.map((id) => ({ id, revision: 1, verified: !warnings.some((w) => w.point_id === id) })),
            venue: { id: 'tier/ccf-a-ai-ml-conf', name: 'CCF-A AI/ML conferences' },
            references: { included: ['li2021fourier', 'lu2021learning'], excluded: [] },
            runs: { included: state.runs.filter((r) => b.points.includes(r.point_id ?? '') && r.mark !== 'void').map((r) => r.id), excluded: [] },
          },
          warnings,
        },
        201,
      );
    }

    if (sub === '/points' && method === 'GET') {
      const archived = query.get('archived') === 'true';
      const statuses = query.getAll('status');
      const origin = query.get('origin');
      return json({
        items: state.points
          .filter(
            (p) => (archived || p.status !== 'archived') && (statuses.length === 0 || statuses.includes(p.status)) && (!origin || p.origin === origin),
          )
          .map(summaryRow),
      });
    }
    if (sub === '/points' && method === 'POST') {
      const b = body as { idea?: string; title?: string; hypothesis?: string; papers?: string[]; venue?: string };
      const idea = (b.idea ?? '').trim();
      if (!idea) return error(422, 'validation_failed', 'the idea must not be empty', { fields: ['idea'] });
      const ts = now();
      const p: ResearchPoint = {
        ...clone(fx.points[2]!),
        id: nextId('P', state.points),
        slug: '',
        origin: 'user',
        status: 'unverified',
        title: (b.title ?? idea).split('\n')[0]!.slice(0, 120),
        problem: idea,
        hypothesis: b.hypothesis ?? null,
        flags: { needs_input: false, paused: false, failed: false, stale: false },
        conclusion: null,
        cost_usd: 0,
        primary_venue: b.venue ?? null,
        history: [{ from: null, to: 'unverified', action: 'create', actor: WEB_USER, reason: null, ts }],
        revision: 1,
        created_at: ts,
        updated_at: ts,
      };
      state.points.push(p);
      emit('point.created', p.id, {}, WEB_USER);
      return json(detail(p), 201);
    }
    if ((m = sub.match(/^\/points\/([^/]+)$/)) && method === 'GET') {
      const p = state.points.find((x) => x.id === decodeURIComponent(m![1]!));
      return p ? json(detail(p)) : error(404, 'point.not_found', 'Research point not found.');
    }
    if ((m = sub.match(/^\/points\/([^/]+)\/([a-z]+)$/)) && method === 'POST') {
      const p = state.points.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!p) return error(404, 'point.not_found', 'Research point not found.');
      const b = body as PointActionRequest;
      if (b?.revision !== p.revision) {
        return error(409, 'conflict', `${p.id} was changed elsewhere (revision ${p.revision}, request had ${b?.revision}).`, {
          expected: b?.revision,
          actual: p.revision,
        });
      }
      const failed = pointAction(p, m[2] as PointAction, b);
      return failed ?? json(detail(p));
    }

    if (sub === '/points:verify' && method === 'POST') {
      const b = body as { ids?: string[]; depth?: string };
      return json(newJob('verify', { point_ids: b?.ids ?? [], ...(b?.depth ? { depth: b.depth } : {}) }), 202);
    }

    if (sub === '/questions' && method === 'GET') {
      const status = query.get('status') ?? 'open';
      return json({ items: state.questions.filter((q) => status === 'all' || q.status === status) });
    }
    if ((m = sub.match(/^\/questions\/([^/]+)\/answer$/)) && method === 'POST') {
      const q = state.questions.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!q) return error(404, 'question.not_found', 'Question not found.');
      if (q.status !== 'open') return error(409, 'question.not_open', 'This question was already answered or cancelled.');
      const b = body as AnswerRequest;
      if (!b?.answer?.trim()) return error(422, 'validation_failed', 'An answer is required.');
      Object.assign(q, { status: 'answered', answer: b.answer, option_index: b.option_index ?? null, answered_at: now() });
      if (q.point_id && !state.questions.some((x) => x.status === 'open' && x.blocking && x.point_id === q.point_id)) {
        const p = state.points.find((x) => x.id === q.point_id);
        if (p) {
          p.flags = { ...p.flags, needs_input: false };
          p.revision += 1;
        }
      }
      emit('question.answered', q.id, { point_id: q.point_id ?? null }, { kind: 'user', id: 'web' });
      return json(q);
    }

    if (sub === '/jobs' && method === 'GET') {
      const kind = query.get('kind');
      return json({ items: state.jobs.filter((j) => !kind || j.kind === kind) });
    }
    if (sub === '/jobs' && method === 'POST') {
      const b = body as { kind: Job['kind']; params: Record<string, unknown> };
      if (b.kind === 'explore' && state.jobs.some((j) => j.kind === 'explore' && ACTIVE_JOB_STATES.includes(j.state))) {
        return error(409, 'job.already_running', 'An exploration is already running in this workspace.', { job_id: state.jobs.find((j) => j.kind === 'explore' && ACTIVE_JOB_STATES.includes(j.state))?.id });
      }
      return json(newJob(b.kind, b.params ?? {}), 202);
    }
    if ((m = sub.match(/^\/jobs\/([^/]+)$/)) && method === 'GET') {
      const j = state.jobs.find((x) => x.id === decodeURIComponent(m![1]!));
      return j ? json(j) : error(404, 'job.not_found', 'Job not found.');
    }
    if ((m = sub.match(/^\/jobs\/([^/]+)\/report$/)) && method === 'GET') {
      const report = state.reports[decodeURIComponent(m[1]!)];
      return report
        ? new Response(report, { status: 200, headers: { 'Content-Type': 'text/markdown; charset=utf-8' } })
        : error(404, 'report.not_found', 'No report yet.');
    }
    if ((m = sub.match(/^\/jobs\/([^/]+)\/(pause|resume|cancel)$/)) && method === 'POST') {
      const j = state.jobs.find((x) => x.id === decodeURIComponent(m![1]!));
      if (!j) return error(404, 'job.not_found', 'Job not found.');
      const control = m[2] as 'pause' | 'resume' | 'cancel';
      // Same rules as core JobService: terminal jobs refuse, orphaned jobs resume or cancel.
      const allowed =
        control === 'pause'
          ? ['pending', 'running', 'waiting_input'].includes(j.state)
          : control === 'resume'
            ? RESUMABLE_JOB_STATES.includes(j.state)
            : ACTIVE_JOB_STATES.includes(j.state);
      if (!allowed) return error(409, 'job.invalid_transition', `job ${j.id} is ${j.state}`, { job_id: j.id, state: j.state, control });
      const from = j.state;
      const next = { pause: 'paused', resume: 'running', cancel: 'cancelled' } as const;
      j.state = next[control];
      if (j.state === 'running') j.reason = null;
      emit('job.state_changed', j.id, { from, to: j.state });
      return json(j);
    }
    if (sub === '/chat' && method === 'POST') return chat(body as never);
    if (sub === '/events') return error(400, 'mock.sse', 'Use the mock EventSource.');
    return error(404, 'not_found', `No mock route for ${method} ${path}`);
  };

  const fetch: FetchLike = async (input, init) => {
    const url = new URL(input, 'http://orange.mock');
    const method = (init.method ?? 'GET').toUpperCase();
    const path = url.pathname.replace(/^\/api/, '');
    const headers = new Headers(init.headers);
    let body: unknown;
    if (typeof init.body === 'string' && init.body) {
      try {
        body = JSON.parse(init.body);
      } catch {
        body = init.body;
      }
    }
    requests.push({ method, path, query: url.searchParams, headers, body });
    if (options.latencyMs) await new Promise((r) => setTimeout(r, options.latencyMs));
    const failure = failures.findIndex((f) => f.method === method && f.path.test(path));
    if (failure >= 0) return failures.splice(failure, 1)[0]!.response();
    if (method !== 'GET' && headers.get('X-Orange-Client') !== 'web') {
      return error(403, 'permission_denied', 'Missing X-Orange-Client header.');
    }
    return handle(method, path, url.searchParams, body);
  };

  const eventSource: EventSourceFactory = (url) => new MockEventSource(url, sources);

  // -- dev simulation ----------------------------------------------------------------------------
  // [role, activity_key, free text in the agent language]
  const ACTIVITIES = [
    ['explorer.gap', 'exploring', 'Generating idea cards'],
    ['explorer.transfer', 'exploring', 'Generating idea cards'],
    ['explorer.data', 'exploring', 'Generating idea cards'],
    ['novelty_critic', 'screening', 'Checking novelty against retrieved literature'],
    ['judge', 'scoring', 'Scoring candidates on the rubric'],
    ['venue_assessor', 'assessing', 'Assessing fit with target venues'],
  ] as const;
  const PHASES = ['exploring', 'deduplicating', 'screening', 'scoring', 'verifying', 'assessing'];
  let tick = 0;
  const timer = options.simulate
    ? setInterval(() => {
        tick += 1;
        for (const j of state.jobs) {
          if (j.state !== 'running' || !j.progress) continue;
          const p: JobProgress = { ...j.progress };
          p.spent = Math.round((p.spent + 0.35 + Math.random() * 0.4) * 100) / 100;
          p.phase = PHASES[tick % PHASES.length]!;
          p.agents = [0, 1, 2].map((k) => {
            const [role, activity_key, activity] = ACTIVITIES[(tick + k) % ACTIVITIES.length]!;
            return { role, activity_key, activity };
          });
          if (tick % 6 === 0) {
            if (p.round < p.max_rounds) p.round += 1;
            p.points_added += 1;
          }
          if (tick % 9 === 0) p.points_dropped += 1;
          j.progress = p;
          if (j.kind !== 'explore' && tick % 4 === 0) {
            j.state = 'completed';
            j.has_report = true;
            state.reports[j.id] = `# ${j.kind} report\n\nFinished in the mock backend.`;
            emit('job.state_changed', j.id, { from: 'running', to: 'completed' });
            continue;
          }
          emit('job.progress', j.id, { progress: p, state: j.state });
          if (tick % 3 === 0) {
            state.budget = { ...state.budget, spent: Math.round((state.budget.spent + 0.5) * 100) / 100 };
            emit('budget.charged', j.id, { cost_usd: 0.07, role: 'explorer', job_id: j.id, point_id: null });
          }
        }
      }, 3000)
    : undefined;

  return {
    state,
    requests,
    fetch,
    eventSource,
    sources,
    emit,
    /** Complete the direction analyses started by PUT /direction (tests; dev mode does it after 2.5 s). */
    finishAnalyses,
    /** Add an interrupted job whose workspace folder was unreachable (`GET /jobs/orphaned`). */
    addOrphan(entry: OrphanedJob) {
      orphans.push(entry);
    },
    /** Make the next matching request fail with `status` and an error envelope (tests). */
    failNext(method: string, path: RegExp, status: number, code = 'conflict', message = 'Changed elsewhere', details: Record<string, unknown> = {}) {
      failures.push({ method, path, response: () => error(status, code, message, details) });
    },
    stop() {
      if (timer) clearInterval(timer);
    },
  };
}

export type MockBackend = ReturnType<typeof createMockBackend>;
