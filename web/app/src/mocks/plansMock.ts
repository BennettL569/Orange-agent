/**
 * Mock of the experiment plan (orange_server/routes/plans.py) and of what it says about evidence. Drafts, locks,
 * answers and the verdict behave like the server; the comparison is a small version of `plans/rules.py`: runs are
 * matched by what the user said or by their labels `role` and `dataset`, values by their name, and nothing is
 * read into other names. Tests put richer answers into `state.comparison`.
 */
import type {
  EventDataByType,
  EventType,
  EvidencePlan,
  EvidenceRequest,
  ImportRunPlan,
  LedgerEntry,
  MatchPlanRequest,
  OrangeEvent,
  PlanComparison,
  PlanContent,
  PlanPage,
  PlanValue,
  ResearchPoint,
  Rigor,
  RunSummary,
} from '@orange/sdk';

const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });
const error = (status: number, code: string, message: string, details: Record<string, unknown> = {}) => json({ error: { code, message, details } }, status);

type Version = NonNullable<PlanPage['current']>;
interface Kept {
  draft: PlanContent | null;
  draftAt: string | null;
  draftSeq: number;
  planSeq: number;
  versions: Version[];
  runs: PlanPage['runs'];
  values: PlanPage['values'];
  verdict: PlanPage['verdict'];
}

const nothing = (): Kept => ({ draft: null, draftAt: null, draftSeq: 0, planSeq: 0, versions: [], runs: {}, values: {}, verdict: null });
export const createPlansState = () => ({
  plans: {} as Record<string, Kept>,
  /** Instead of the computed comparison, by point. */
  comparison: {} as Record<string, Partial<PlanComparison> | null>,
  /** Instead of the computed `plan` of evidence, by point. */
  evidence: {} as Record<string, EvidencePlan | undefined>,
  target: null as PlanPage['target'],
});

const same = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();
const mean = (values: number[]) => (values.length ? values.reduce((a, b) => a + b, 0) / values.length : null);
const clone = <T,>(v: T): T => structuredClone(v);
const FIELDS = ['hypothesis', 'metrics', 'baselines', 'datasets', 'seeds', 'ablations', 'success', 'stop', 'steps', 'budget', 'limits'] as const;

function missing(plan: PlanContent): string[] {
  const out: string[] = plan.hypothesis ? [] : ['hypothesis'];
  for (const group of ['metrics', 'baselines', 'datasets', 'ablations'] as const) {
    if (!plan[group].length && group !== 'ablations') out.push(group);
    plan[group].forEach((item, i) => {
      if (!item.name.trim()) out.push(`${group}.${i}.name`);
      if (group === 'metrics' && plan.metrics[i]!.better === null) out.push(`${group}.${i}.better`);
    });
  }
  if (plan.seeds === null) out.push('seeds');
  return [...out, ...(['success', 'stop'] as const).filter((k) => !plan[k])];
}

export function createPlansMock({
  points,
  runs,
  experiments,
  ledger,
  state,
  user,
  emit,
  newExperiment,
}: {
  points: () => ResearchPoint[];
  runs: () => RunSummary[];
  experiments: () => { id: string; point_id?: string | null }[];
  ledger: () => LedgerEntry[];
  state: ReturnType<typeof createPlansState>;
  user: OrangeEvent['actor'];
  emit: <T extends EventType>(type: T, subject: string | null, data: EventDataByType[T], actor?: OrangeEvent['actor']) => OrangeEvent;
  newExperiment: (title: string, point: string) => string;
}) {
  const kept = (pid: string): Kept => (state.plans[pid] ??= nothing());
  const own = (pid: string) => runs().filter((r) => r.point_id === pid);
  const currentOf = (pid: string) => kept(pid).versions.at(-1);

  const prefill = (p: ResearchPoint): PlanContent => ({
    hypothesis: p.hypothesis ?? '',
    metrics: [],
    baselines: [],
    datasets: (p.resources?.datasets ?? []).map((name) => ({ name, note: '' })),
    seeds: 3,
    ablations: [],
    success: p.validation?.success_threshold ?? '',
    stop: p.validation?.kill_criteria ?? '',
    steps: p.validation?.mve_plan || p.validation?.upgrade_experiment || '',
    budget: p.resources?.compute ?? '',
    limits: '',
  });

  /** What a run is in the plan: the user's word, else its labels. */
  const matched = (pid: string, plan: PlanContent, run: RunSummary): PlanComparison['runs'][number] => {
    const said = kept(pid).runs[run.id];
    const role = said ? said.name : (run.labels.role ?? '');
    const arm = (['baseline', 'ablation'] as const).find((k) => (said ? said.kind === k : plan[`${k}s`].some((i) => same(i.name, role))));
    const kind = said ? said.kind : same(role, 'method') ? 'method' : (arm ?? null);
    const name = arm ? (plan[`${arm}s`].find((i) => same(i.name, role))?.name ?? '') : '';
    const named = said?.datasets ?? (run.labels.dataset ? [run.labels.dataset] : plan.datasets.length === 1 ? [plan.datasets[0]!.name] : []);
    const datasets = plan.datasets.filter((d) => named.some((n) => same(n, d.name))).map((d) => d.name);
    const unusable = run.mark === 'void' ? 'void' : run.status !== 'succeeded' ? 'not_succeeded' : null;
    return { run: run.id, kind, name, datasets, source: said ? 'user' : kind ? 'label' : 'none', not_counted: unusable ?? (named.length && !datasets.length ? 'other_dataset' : null) };
  };

  const compare = (pid: string): PlanComparison | null => {
    const now = currentOf(pid);
    const override = state.comparison[pid];
    if (!now || override === null) return null;
    const { plan } = now;
    const rows = own(pid).map((r) => matched(pid, plan, r));
    const counted = rows.filter((r) => r.kind && r.kind !== 'none' && !r.not_counted);
    const each = typeof plan.seeds === 'number' ? plan.seeds : 1;
    const arms = [{ kind: 'method' as const, name: '' }, ...plan.baselines.map((b) => ({ kind: 'baseline' as const, name: b.name }))];
    const of = (kind: string, name: string, dataset: string | null) => counted.filter((r) => r.kind === kind && r.name === name && (dataset === null || r.datasets.includes(dataset))).map((r) => r.run);
    const items = [
      ...plan.datasets.flatMap((d) => arms.map((a) => ({ ...a, dataset: d.name, wanted: each, runs: of(a.kind, a.name, d.name) }))),
      ...plan.ablations.map((a) => ({ kind: 'ablation' as const, name: a.name, dataset: null, wanted: 1, runs: of('ablation', a.name, null) })),
    ].map((i) => ({ ...i, got: Math.min(i.runs.length, i.wanted), without_seed: 0 }));
    /** The names of a planned metric in the results; `null` while that is open. */
    const names = (metric: string): PlanValue[] | null => {
      const said = Object.entries(kept(pid).values).find(([k]) => same(k, metric))?.[1].values;
      if (said) return said === 'not_measured' ? [] : said;
      const hit = ledger().find((e) => counted.some((r) => r.run === e.run_id) && same(e.name, metric));
      return hit ? [{ name: hit.name, split: hit.split ?? null, dataset: null }] : null;
    };
    const values = (ids: string[], metric: PlanValue) => ledger().filter((e) => ids.includes(e.run_id) && e.name === metric.name && (metric.split === null || (e.split ?? '') === metric.split)).map((e) => e.value);
    const open = plan.metrics.filter((m) => counted.length > 0 && names(m.name) === null);
    const found = [...new Map(ledger().filter((e) => counted.some((r) => r.run === e.run_id)).map((e) => [`${e.name}|${e.split}`, { name: e.name, split: e.split ?? null }])).values()];
    const source = (rid: string) => {
      const run = runs().find((x) => x.id === rid)!;
      return { run: rid, folder: run.folder ?? '', label: rows.find((r) => r.run === rid)!.kind === null ? (run.labels?.role ?? '') : '' };
    };
    const unsaid = rows.filter((r) => r.kind === null && !r.not_counted).map((r) => r.run);
    const homeless = counted.filter((r) => r.kind !== 'ablation' && !r.datasets.length).map((r) => r.run);
    const tables = plan.metrics.flatMap((m) => {
      const named = names(m.name);
      const value = named?.[0] ?? null; // null: an open question; the column stays
      return value || (named === null && counted.length > 0) ? plan.datasets.map((d) => ({ m, d: d.name, value })) : [];
    });
    const started = counted.map((r) => runs().find((x) => x.id === r.run)!).filter((r) => r.started_at).sort((a, b) => a.started_at!.localeCompare(b.started_at!));
    const first = started[0];
    const early = started.filter((r) => r.started_at! < kept(pid).versions[0]!.locked_at).map((r) => r.id);
    return {
      got: items.reduce((n, i) => n + i.got, 0),
      wanted: items.reduce((n, i) => n + i.wanted, 0),
      items,
      time: counted.length
        ? { state: !first ? 'cannot_tell' : early.length ? 'no_fit' : 'fit', locked_at: kept(pid).versions[0]!.locked_at, first_run: first?.id ?? null, first_started_at: first?.started_at ?? null, first_check: first?.start_check ?? null, unknown: [] }
        : null,
      deviations: early.length ? [{ kind: 'started_before_lock', runs: early, datasets: [], counted: true, metric: null, version: null, changed: [], reason: '' }] : [],
      questions: [
        ...(unsaid.length ? [{ kind: 'run_not_said' as const, runs: unsaid, sources: unsaid.map(source), metric: null, values: [], taken: false, datasets: [] }] : []),
        ...(homeless.length ? [{ kind: 'dataset_not_said' as const, runs: homeless, sources: homeless.map(source), metric: null, values: [], taken: false, datasets: [] }] : []),
        ...open.map((m) => ({ kind: 'name_open' as const, runs: counted.map((r) => r.run), sources: [], metric: m.name, values: found, taken: false, datasets: plan.datasets.map((d) => d.name) })),
      ],
      numbers: tables.map(({ m, d, value }) => {
        const ours = value && mean(values(of('method', '', d), value));
        return {
          open: value ? null : 'name_open',
          open_runs: [],
          open_values: [],
          by_name: value !== null && same(value.name, m.name),
          metric: m.name,
          better: m.better!,
          dataset: d,
          rows: arms.map((a) => {
            const got = value ? values(of(a.kind, a.name, d), value) : [];
            const avg = mean(got);
            return { ...a, mean: avg, std: got.length > 1 ? 0.01 : null, n: got.length, difference: a.kind === 'method' || avg === null || ours === null ? null : ours - avg, looks_percent: false };
          }),
        };
      }),
      set_aside: rows.filter((r) => r.kind === 'none').map((r) => ({ run: r.run, reason: 'set_aside', why: kept(pid).runs[r.run]?.why ?? '', started: 'after', at: kept(pid).runs[r.run]?.at ?? null })),
      not_counted: rows.flatMap((r) => (r.not_counted && r.not_counted !== 'other_dataset' ? [{ run: r.run, reason: r.not_counted, why: '', started: null, at: null }] : [])),
      runs: rows,
      started: rows.filter((r) => r.kind !== 'none' && !r.not_counted && !early.includes(r.run)).map((r) => r.run),
      pairs: tables.flatMap(({ m, d, value }) =>
        (value ? plan.baselines : [])
          .map((b) => ({ planned_metric: m.name, dataset: d, planned_baseline: b.name, metric: value!.name, split: value!.split, renamed: {}, better: m.better!, method: of('method', '', d), baseline: of('baseline', b.name, d), ablation: of('ablation', '', null) }))
          .filter((pair) => pair.method.length && pair.baseline.length),
      ),
      to_run: items.filter((i) => i.got < i.wanted),
      ...override,
    };
  };

  const view = (p: ResearchPoint, version?: number): Response => {
    const k = kept(p.id);
    const current = version === undefined ? k.versions.at(-1) : k.versions.find((v) => v.version === version);
    const suggested = k.draft ?? k.versions.length > 0 ? null : prefill(p);
    const open = k.draft ?? suggested;
    const page: PlanPage = {
      point_id: p.id,
      archived: p.status === 'archived',
      draft: k.draft,
      draft_seq: k.draftSeq,
      draft_saved_at: k.draftAt,
      prefill: suggested,
      prefill_from: suggested ? FIELDS.filter((f) => f !== 'seeds' && (suggested[f] as string | unknown[] | null)?.toString()) : [],
      prefill_cut: [],
      card: {
        hypothesis: p.hypothesis ?? '',
        method: p.method ?? '',
        mve_plan: p.validation?.mve_plan ?? '',
        upgrade_experiment: p.validation?.upgrade_experiment ?? '',
        success: p.validation?.success_threshold ?? '',
        stop: p.validation?.kill_criteria ?? '',
      },
      missing: open ? missing(open) : [],
      suggest: { metrics: [{ name: 'accuracy', better: 'higher' }], baselines: [], datasets: [] },
      earlier_runs: own(p.id).filter((r) => r.mark !== 'void' && k.runs[r.id]?.kind !== 'none').map((r) => r.id),
      plan_seq: k.planSeq,
      versions: k.versions.map((v, i) => ({
        version: v.version,
        locked_at: v.locked_at,
        locked_by: 'user',
        reason: v.reason,
        sha256: v.sha256,
        changed: i === 0 ? [] : FIELDS.filter((f) => JSON.stringify(v.plan[f]) !== JSON.stringify(k.versions[i - 1]!.plan[f])),
        clock_back: false,
      })),
      current: current ?? null,
      claim_differs: false,
      comparison: compare(p.id),
      results_unreadable: state.comparison[p.id] === null,
      evidence_since: [],
      runs: k.runs,
      values: k.values,
      verdict: k.verdict,
      target: state.target,
    };
    return json(page);
  };

  const sheet = (p: ResearchPoint, query: URLSearchParams): string => {
    const k = kept(p.id);
    const old = query.get('version') ? k.versions.find((v) => v.version === Number(query.get('version'))) : query.get('draft') === 'true' ? undefined : k.versions.at(-1);
    const plan = old?.plan ?? k.draft ?? k.versions.at(-1)?.plan ?? prefill(p);
    const names = (items: { name: string }[]) => items.map((i) => `- ${i.name}`).join('\n') || '-';
    return `# ${p.title}\n\n${p.id}, ${old ? `v${old.version}` : 'draft'}\n\n${plan.hypothesis}\n\n${names(plan.metrics)}\n\n${names(plan.baselines)}\n\n${names(plan.datasets)}\n\n${plan.success}\n\n${plan.stop}\n\n${plan.steps}\n`;
  };

  const handle = (method: string, sub: string, query: URLSearchParams, body: unknown): Response | null => {
    const m = sub.match(/^\/points\/([^/]+)\/plan(?:\/(lock|match|verdict|export))?$/);
    if (!m) return null;
    const pid = decodeURIComponent(m[1]!);
    const p = points().find((x) => x.id === pid);
    if (!p) return error(404, 'point.not_found', 'Research point not found.');
    const [, , step] = m;
    const k = kept(pid);
    const asked = query.get('version');
    if (method === 'GET' && asked && !k.versions.some((v) => String(v.version) === asked)) return error(404, 'plan.version_not_found', `no version ${asked}`, { point_id: pid, version: Number(asked) });
    if (method === 'GET') return step === 'export' ? new Response(sheet(p, query), { headers: { 'Content-Type': 'text/markdown' } }) : view(p, asked ? Number(asked) : undefined);
    if (p.status === 'archived') return error(409, 'plan.point_archived', `${pid} is archived`, { point_id: pid });
    const conflict = () => error(409, 'conflict', `the experiment plan of ${pid} changed since it was read`, { point_id: pid, draft_seq: k.draftSeq, plan_seq: k.planSeq });
    const at = new Date().toISOString();

    if (method === 'PUT' && !step) {
      const b = body as { plan: PlanContent | null; draft_seq: number };
      const errors = b.plan && typeof b.plan.seeds === 'string' && b.plan.seeds !== 'none' ? [{ field: 'seeds', code: 'seeds' }] : [];
      if (errors.length) return error(422, 'plan.invalid', 'the plan has invalid entries', { errors });
      const next = b.plan && JSON.stringify(b.plan) === JSON.stringify(k.versions.at(-1)?.plan) ? null : b.plan;
      if (JSON.stringify(next) === JSON.stringify(k.draft)) return view(p);
      if (b.draft_seq !== k.draftSeq) return conflict();
      k.draft = clone(next);
      k.draftSeq = emit('plan.saved', pid, { plan: next } as EventDataByType['plan.saved'], user).seq;
      k.draftAt = next ? at : null;
      return view(p);
    }
    if (step === 'lock') {
      const b = body as { draft_seq: number; plan_seq: number; reason?: string; count_earlier_runs?: boolean };
      if (b.draft_seq !== k.draftSeq || b.plan_seq !== k.planSeq) return conflict();
      const last = k.versions.at(-1);
      const plan = k.draft ?? last?.plan ?? prefill(p);
      if (missing(plan).length) return error(422, 'plan.incomplete', 'the plan is not complete', { missing: missing(plan) });
      if (last && !k.draft) return error(422, 'plan.unchanged', 'nothing changed', { version: last.version });
      if (last && !b.reason?.trim()) return error(422, 'plan.reason_required', 'say why the plan changes', { point_id: pid });
      const mine = experiments().filter((e) => e.point_id === pid);
      const experiment = last?.experiment_id ?? (mine.length === 1 ? mine[0]!.id : newExperiment(p.title, pid));
      const version = (last?.version ?? 0) + 1;
      if (!last && !b.count_earlier_runs) for (const r of own(pid)) if (r.mark !== 'void') k.runs[r.id] = { kind: 'none', name: '', datasets: null, why: 'before_plan', at };
      k.versions.push({
        version,
        title: p.title,
        plan: clone(plan),
        claim: { hypothesis: p.hypothesis ?? '', method: p.method ?? '' },
        reason: b.reason?.trim() ?? '',
        locked_at: at,
        sha256: String(version).repeat(64).slice(0, 64),
        experiment_id: experiment,
        path: `experiments/${experiment}/contract.yaml`,
        file: 'ok',
      });
      k.draft = null;
      k.draftAt = null;
      k.draftSeq = k.planSeq = emit('plan.locked', pid, { version } as EventDataByType['plan.locked'], user).seq;
      return view(p);
    }
    if (!k.versions.length) return error(409, 'plan.not_locked', `the plan of ${pid} is not locked`, { point_id: pid });
    if (step === 'match') {
      const b = body as MatchPlanRequest;
      if (b.plan_seq !== k.planSeq) return conflict();
      for (const [rid, item] of Object.entries(b.runs ?? {}))
        if (item) k.runs[rid] = { kind: item.kind, name: item.name ?? '', datasets: item.datasets ?? null, why: item.why ?? '', at };
        else delete k.runs[rid];
      for (const [metric, values] of Object.entries(b.values ?? {}))
        if (values) k.values[metric] = { values, at };
        else delete k.values[metric];
      k.planSeq = emit('plan.matched', pid, { runs: b.runs ?? {}, values: b.values ?? {} } as EventDataByType['plan.matched'], user).seq;
      return view(p);
    }
    const b = body as { verdict: NonNullable<PlanPage['verdict']>['verdict'] | null; note?: string };
    k.verdict = b.verdict ? { version: k.versions.length, verdict: b.verdict, note: b.note ?? '', at } : null;
    emit('plan.judged', pid, { version: k.versions.length, verdict: b.verdict, note: b.note ?? '' } as EventDataByType['plan.judged'], user);
    return view(p);
  };

  return {
    handle,
    seq: (pid: string) => kept(pid).planSeq,
    /** Where a run of the point goes when the import names no experiment and no title. */
    experiment: (pid: string) => currentOf(pid)?.experiment_id,
    /** `plan` of an import answer. */
    afterImport: (run: RunSummary): ImportRunPlan | null => {
      const found = run.point_id ? compare(run.point_id) : null;
      if (!found) return null;
      const { runs: rows, got, wanted, to_run, questions } = found;
      const row = rows.find((r) => r.run === run.id)!;
      return { version: currentOf(run.point_id!)!.version, item: row, datasets: row.datasets, not_counted: row.not_counted, got, wanted, to_run, questions };
    },
    /** What the plan says about evidence: by the lock time alone, as far as this mock goes. */
    evidence: (pid: string, body: EvidenceRequest): EvidencePlan | undefined => {
      const now = currentOf(pid);
      if (state.evidence[pid] || !now) return state.evidence[pid];
      const named = [...body.method, ...body.baseline, ...(body.ablation ?? [])];
      const late = own(pid).filter((r) => named.includes(r.id) && r.started_at && r.started_at < now.locked_at).map((r) => ({ run: r.id, why: 'started_before', said: '', at: null }));
      const planned = now.plan.metrics.some((m) => same(m.name, body.metric));
      const [reason, swap] = !planned ? ['metric_not_in_plan', 'no'] : late.length ? ['locked_after_runs', 'cannot_tell'] : ['planned_before_runs', 'yes'];
      const about = (item: keyof Rigor, verdict: string) => {
        // as `PlanCheck.evidence`: the user's word counts where the plan cannot tell, and as a "no" everywhere
        const word = body.rigor?.[item];
        const user = typeof word === 'boolean' && (verdict === 'cannot_tell' || word === false || (reason === 'locked_after_runs' && Boolean(body.rigor_notes?.[item]?.trim())));
        return { answer: verdict as 'yes' | 'no' | 'cannot_tell', reason: reason!, runs: reason === 'metric_not_in_plan' ? named.map((run) => ({ run })) : late, version: now.version, source: user ? ('user' as const) : ('plan' as const) };
      };
      return {
        version: now.version,
        sha256: now.sha256,
        locked_at: now.locked_at,
        answers: { preregistered_metric: about('preregistered_metric', reason === 'planned_before_runs' ? 'yes' : 'no'), no_post_hoc_metric_swap: about('no_post_hoc_metric_swap', swap!) },
        compared: { baselines: [], baselines_planned: now.plan.baselines.length, datasets: [], datasets_planned: now.plan.datasets.length, added_later: [] },
        said: [],
        left_out: [],
        still_to_run: [],
        other_metrics: [],
      };
    },
  };
}
