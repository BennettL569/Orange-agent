import type { PlanContent, PlanPage, RunSummary } from '@orange/sdk';
import type { createMockBackend } from '../mocks/backend';

type Backend = ReturnType<typeof createMockBackend>;

export const PLAN: PlanContent = {
  hypothesis: 'Neural operators localise defects on any mesh.',
  metrics: [
    { name: 'accuracy', better: 'higher', note: '' },
    { name: 'memory', better: 'lower', note: 'GB' },
  ],
  baselines: [{ name: 'CNN', note: '' }],
  datasets: [{ name: 'Plate A', note: '' }],
  seeds: 2,
  ablations: [],
  success: 'Accuracy two points higher.',
  stop: 'After two weeks.',
  steps: '',
  budget: '',
  limits: '',
};

/** Lock `plan` for the point on the server, before the page is opened. */
export function lockPlan(backend: Backend, pid = 'P0006', plan: Partial<PlanContent> = {}, over: { locked_at?: string; draft?: PlanContent } = {}) {
  const locked_at = over.locked_at ?? '2026-12-01T08:00:00Z';
  const version = { version: 1, title: pid, plan: { ...PLAN, ...plan }, claim: { hypothesis: '', method: '' }, reason: '', locked_at, sha256: '1'.repeat(64), experiment_id: 'E0001', path: 'experiments/E0001/contract.yaml', file: 'ok' as const };
  backend.state.plans.plans[pid] = { draft: over.draft ?? null, draftAt: over.draft ? '2026-12-02T08:00:00Z' : null, draftSeq: 3, planSeq: 7, versions: [version], runs: {}, values: {}, verdict: null };
}

/** An imported run of the point with its values. */
export function addRun(backend: Backend, id: string, labels: RunSummary['labels'], values: Record<string, number> = {}, over: Partial<RunSummary> = {}) {
  const { runs, ledger } = backend.state;
  const run = { ...runs.find((r) => r.id === 'R0002')!, id, point_id: 'P0006', labels, seeds: { seed: 1 }, started_at: '2026-12-03T09:00:00Z', start_check: 'zoned' as const, mark: 'none' as const, metrics: values, ...over };
  runs.push(run);
  for (const [name, value] of Object.entries(values)) ledger.push({ ...ledger[0]!, id: `led_${id}_${name}`, run_id: id, point_id: run.point_id, name, value, split: null, seed: 1 });
}

/** Two finished runs of each side on the planned dataset. */
export function addResults(backend: Backend, names: { accuracy: string; memory: string } = { accuracy: 'accuracy', memory: 'memory' }) {
  for (const [id, role, acc, mem] of [['R0011', 'method', 0.91, 4], ['R0012', 'method', 0.93, 4], ['R0013', 'CNN', 0.9, 8], ['R0014', 'CNN', 0.9, 8]] as const)
    addRun(backend, id, { role, dataset: 'Plate A' }, { [names.accuracy]: acc, [names.memory]: mem });
}

/** Put `over` into every view of the plan of P0006 that the server answers with. */
export function changeView(backend: Backend, over: (view: PlanPage) => Partial<PlanPage>) {
  const { fetch } = backend;
  backend.fetch = async (input, init) => {
    const response = await fetch(input, init);
    if (!/\/points\/P0006\/plan(\/(lock|match|verdict))?$/.test(input) || !response.ok) return response;
    const view = (await response.json()) as PlanPage;
    return new Response(JSON.stringify({ ...view, ...over(view) }), { status: response.status, headers: { 'Content-Type': 'application/json' } });
  };
}

/** Hold the `nth` answer to a request back until the returned function is called. Before the page is opened, as all of these. */
export function holdAnswer(backend: Backend, method: string, path: RegExp, nth = 1): () => void {
  const { fetch } = backend;
  let release!: () => void;
  const gate = new Promise<void>((resolve) => { release = resolve; });
  let seen = 0;
  backend.fetch = async (input, init) => {
    const response = await fetch(input, init);
    if ((init?.method ?? 'GET') === method && path.test(input.split('?')[0]!) && ++seen === nth) await gate;
    return response;
  };
  return release;
}
