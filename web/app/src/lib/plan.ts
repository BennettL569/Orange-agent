/**
 * The experiment plan in words, and the plan as a form. The sentences are those of the command line
 * (`orange_cli/commands/exp.py`) and of `evidence.md` (`orange_core/points/plan_text.py`), from `plans.*`.
 */
import {
  isApiError,
  RIGOR_ITEMS,
  type ExperimentEvidence,
  type PlanContent,
  type PlanDeviation,
  type PlanItem,
  type PlannedItem,
  type PlanPage,
  type PlanQuestion,
  type Rigor,
} from '@orange/sdk';
import type { Translator } from '../i18n/useT';

type Tr = Pick<Translator, 't' | 'label' | 'formatDate' | 'formatNumber'>;

const MAX_NAMED = 10;

/** Runs of one reason the user may overrule with "Passed" and a note (`NOTE_COUNTS` in `plans/rules.py`). */
export const NOTE_COUNTS: readonly string[] = ['locked_after_runs', 'other_version'];
/** Answers that the user can change on the plan page. */
export const OPEN_ON_PLAN: readonly string[] = ['name_open', 'split_open', 'runs_not_in_plan', 'metric_not_in_plan'];
/** Reasons with an answer of their own that the user's may replace; then the sentence is `<reason>_user`. */
const OVERRULED: readonly string[] = ['planned_before_runs', ...NOTE_COUNTS];

export const listed = ({ t }: Pick<Tr, 't'>, texts: readonly string[]) => texts.join(t('points.view.list_separator'));
/** At most ten of them, and how many more there are. */
export const someListed = (tr: Pick<Tr, 't'>, texts: readonly string[]) =>
  listed(tr, [...texts.slice(0, MAX_NAMED), ...(texts.length > MAX_NAMED ? [tr.t('plans.compare.more', { n: texts.length - MAX_NAMED })] : [])]);
/** For texts that hold commas themselves. */
const parts = ({ t }: Pick<Tr, 't'>, texts: readonly string[]) => texts.join(t('plans.answer.runs_separator'));
/** Sentences one after the other; Chinese needs no space between them. */
export const sentences = ({ t }: Pick<Tr, 't'>, texts: readonly string[]) => texts.join(t('points.view.list_separator') === '、' ? '' : ' ');
const day = ({ formatDate }: Pick<Tr, 'formatDate'>, at: string) => formatDate(at, { year: 'numeric', month: 'short', day: 'numeric' });

/** `acc (test, CIFAR-100)`. */
export function valueText(tr: Pick<Tr, 't'>, name: string, ...where: (string | false | null | undefined)[]): string {
  const about = where.filter((x): x is string => Boolean(x));
  return about.length ? tr.t('plans.answer.runs', { runs: name, why: listed(tr, about) }) : name;
}

/** What a run or a line of the plan is. */
export function itemText({ t }: Pick<Tr, 't'>, kind: string | null, name: string): string {
  if (kind === 'method') return t('plans.sheet.our_method');
  return kind === 'ablation' ? t('plans.sheet.ablation', { name }) : name;
}

/** `metrics.1.better` → "Metrics, accuracy: Better when higher or lower". */
function fieldText(tr: Pick<Tr, 't' | 'label'>, path: string, plan: PlanContent | null): string {
  const [group = '', index, part] = path.split('.');
  const text = tr.label(`plans.field.${group}`);
  if (index === undefined) return text;
  const items = plan?.[group as 'metrics'];
  const name = (Array.isArray(items) && items[Number(index)]?.name.trim()) || tr.t('web.plan.entry', { n: Number(index) + 1 });
  const item = listed(tr, [text, name]);
  return part ? tr.t('web.plan.entry_part', { item, part: tr.label(`plans.field.${part}`) }) : item;
}

export function fieldsText(tr: Pick<Tr, 't' | 'label'>, paths: readonly string[], plan: PlanContent | null = null): string {
  return (paths.some((p) => p.includes('.')) ? parts : listed)(tr, paths.map((p) => fieldText(tr, p, plan)));
}

/** How many planned results are in, and what is still to run. */
export function progressText(tr: Tr, got: number, wanted: number, toRun: readonly PlanItem[]): string {
  if (!toRun.length) return tr.t('plans.compare.all_in');
  const items = toRun.slice(0, MAX_NAMED).map((i) => openItem(tr, i));
  if (toRun.length > MAX_NAMED) items.push(tr.t('plans.compare.more', { n: toRun.length - MAX_NAMED }));
  return tr.t('plans.compare.progress', { got, wanted, items: parts(tr, items) });
}

const openItem = (tr: Tr, i: Pick<PlanItem, 'kind' | 'name' | 'dataset' | 'got' | 'wanted'>) =>
  tr.t(i.dataset ? 'plans.evidence.item_on' : 'plans.evidence.item', { name: itemText(tr, i.kind, i.name), dataset: i.dataset, missing: i.wanted - i.got, got: i.got, wanted: i.wanted });

/** `3.97900 ± 0.00071`: the mean with as many digits behind the point as its spread. */
export function spreadText({ formatNumber }: Pick<Tr, 'formatNumber'>, mean: number, std: number | null): string {
  const places = std ? Math.max(1 - Math.floor(Math.log10(std)), 0) : null;
  if (std === null || places === null || places > 6) {
    const text = formatNumber(mean, { maximumSignificantDigits: 4 });
    return std === null ? text : `${text} ± ${formatNumber(std, { maximumSignificantDigits: 2 })}`;
  }
  const digits = { minimumFractionDigits: places, maximumFractionDigits: places };
  return `${formatNumber(mean, digits)} ± ${formatNumber(std, digits)}`;
}

export function questionText(tr: Tr, q: PlanQuestion): string {
  // the number of a run with what the user knows it by
  const runs = q.sources.map((s) => valueText(tr, s.run, s.folder && tr.t('plans.question.folder', { folder: s.folder }), s.label && tr.t('plans.question.label', { label: s.label })));
  return tr.t(`plans.question.${q.kind}`, { runs: listed(tr, runs), metric: q.metric, datasets: listed(tr, q.datasets) });
}

export function deviationText(tr: Tr, d: PlanDeviation): string {
  return tr.t(`plans.deviation.${d.kind}`, {
    runs: listed(tr, d.runs),
    datasets: listed(tr, d.datasets),
    counted: d.counted ? 'yes' : 'no',
    metric: d.metric,
    version: d.version,
    fields: fieldsText(tr, d.changed),
    reason: d.reason,
  });
}

/** Why a run is no result of the plan. */
export const notCounted = ({ label }: Pick<Tr, 'label'>, reason: string) =>
  label(`${['other_dataset', 'void'].includes(reason) ? 'plans.why' : 'points.evidence.run_reason'}.${reason}`);

/** Runs with the same reason together: `R0001, R0002 (no start time); R0003 (...)`. */
export function grouped(tr: Pick<Tr, 't'>, runs: readonly { run: string; why: string }[]): string {
  const groups = new Map<string, string[]>();
  for (const { run, why } of runs) groups.set(why, [...(groups.get(why) ?? []), run]);
  return parts(tr, [...groups].map(([why, ids]) => valueText(tr, listed(tr, ids), why)));
}

/** That the user set a run aside: when, and why in the user's words. */
function asideText(tr: Tr, words: string, at: string | null | undefined): string {
  if (!at) return tr.t('plans.why.set_aside');
  return tr.t(`plans.why.set_aside_${words.trim() ? 'because' : 'on'}`, { date: day(tr, at), words: words.trim() });
}

interface NamedRun {
  run: string;
  why?: string;
  said?: string;
  at?: string | null;
}
export const runsText = (tr: Tr, runs: readonly NamedRun[] | undefined): string =>
  grouped(tr, (runs ?? []).map((r) => ({ run: r.run, why: r.why === 'set_aside' ? asideText(tr, r.said ?? '', r.at) : r.why ? tr.label(`plans.why.${r.why}`) : '' })));

/** A start as it stands in run.json: only a time with its zone may be moved into the local one. */
export const startText = ({ formatDate }: Pick<Tr, 'formatDate'>, at: string, check: string | null | undefined) =>
  formatDate(at, { year: 'numeric', month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit', ...(check === 'zoned' ? {} : { timeZone: 'UTC' }) });

/** The times of the plan and of the first run, as `_time_lines` of the command line. */
export function timeLines(tr: Tr, time: NonNullable<NonNullable<PlanPage['comparison']>['time']>): string[] {
  const about = { state: tr.t(`plans.time.${time.state}`), locked: tr.formatDate(time.locked_at) };
  const { first_run: run, first_started_at: at, first_check: check } = time;
  const out =
    run === null || at === null
      ? [tr.t('plans.time.no_start', about)]
      : [
          tr.t('plans.time.first', {
            ...about,
            run,
            started: startText(tr, at, check),
            check: check ?? 'not_noted',
          }),
        ];
  if (time.unknown.length) out.push(tr.t('plans.time.unknown', { runs: runsText(tr, time.unknown) }));
  return [...out, tr.t('plans.evidence.limit')];
}

const JOINER = /(?<=[\p{L}\p{N}_])(\s*)-\1(?=[\p{L}_])|(?<=[a-z0-9])(?<!\de)(\s*)-\2(?=\d)/gu;
/** As `norm` in orange_core/plans/model.py: case, white space, `_` and a joining `-` make no other name, a sign does. */
function norm(name: string): string {
  const key = name.normalize('NFKC').toLowerCase().replace(/[\u2010-\u2014\u2212]/g, '-').replace(JOINER, ' ');
  return key.replace(/[\s_]+/g, ' ').replace(/(?<!\p{Nd}) | (?!\p{Nd})/gu, '');
}
const sameName = (a: string, b: string) => norm(a) === norm(b);
/** Whether `names` has `name`, in any spelling: a new version may write it differently. */
export const hasName = (names: readonly string[], name: string) => names.some((n) => sameName(n, name));
/** What the user said about a planned metric. */
export const saidAbout = (view: PlanPage, metric: string) => Object.entries(view.values).find(([name]) => sameName(name, metric))?.[1];

// -- recorded evidence ---------------------------------------------------------------------------

/** What the plan says about one item of the rigor checklist; `null` for an item it does not speak about. */
export function answerText(tr: Tr, e: ExperimentEvidence, item: keyof Rigor): string | null {
  const answer = e.plan?.answers[item];
  if (!answer) return null;
  const user = OVERRULED.includes(answer.reason) && answer.source === 'user' ? '_user' : '';
  const other = e.better === 'higher' ? 'lower' : 'higher';
  return tr.t(`plans.answer.${answer.reason}${user}`, {
    runs: runsText(tr, answer.runs),
    metric: e.metric,
    version: answer.version,
    planned: answer.reason === 'direction_differs' ? other : e.better,
  });
}

/** Which evidence this is: the metric, what it was compared with, and its strength. */
export function evidenceLine(tr: Pick<Tr, 't'>, e: ExperimentEvidence): string {
  const did = e.plan?.compared;
  const against = did?.baselines.length ? valueText(tr, listed(tr, did.baselines), listed(tr, did.datasets)) : listed(tr, e.runs.filter((r) => r.arm === 'baseline').map((r) => r.run_id));
  return tr.t('points.evidence.line', { metric: valueText(tr, e.metric, splitText(tr, e)), baseline: against, score: e.e_score });
}

/** The data split of the evidence; some of its runs may have their value from another one. */
export const splitText = ({ t }: Pick<Tr, 't'>, e: Pick<ExperimentEvidence, 'split' | 'notes'>): string =>
  e.split && e.notes.includes('other_split') ? t('points.evidence.split_some', { split: e.split }) : e.split ?? '';

/** Which value a run has where it is another one than that of the evidence: `accuracy (val)`. */
export const ownValueText = (tr: Pick<Tr, 't'>, e: Pick<ExperimentEvidence, 'split'>, run: { metric?: string | null; split?: string | null }): string =>
  run.metric ? valueText(tr, run.metric, run.split || (e.split && tr.t('points.evidence.no_split'))) : '';

/** That the user has said something else about runs of the recorded evidence since; empty when not. */
export const sinceText = (tr: Tr, runs: readonly NamedRun[] | undefined): string => (runs?.length ? tr.t('plans.evidence.since', { runs: runsText(tr, runs) }) : '');

/** What the evidence lacks to count as verified by experiment, or that it is enough (`points.evidence.<code>`). */
export function evidenceStanding(e: Pick<ExperimentEvidence, 'e_score' | 'rigor'>): 'enough' | 'score_open' | 'rigor_open' | 'both_open' {
  const rigor = RIGOR_ITEMS.every((item) => e.rigor[item] === true);
  if (e.e_score >= 3) return rigor ? 'enough' : 'rigor_open';
  return rigor ? 'score_open' : 'both_open';
}

/** What a reader has to know besides the two answers, one sentence each. */
export function planLines(tr: Tr, e: ExperimentEvidence): string[] {
  const plan = e.plan;
  if (!plan) return [];
  const { t } = tr;
  const num = (v: number | null) => (v === null ? '—' : tr.formatNumber(v, { maximumSignificantDigits: 4 }));
  const out = [t('plans.evidence.version', { version: plan.version, time: tr.formatDate(plan.locked_at) })];
  for (const s of plan.said ?? [])
    out.push(
      s.name === null
        ? t('plans.evidence.said_not_measured', { metric: s.metric, date: day(tr, s.at) })
        : t('plans.evidence.said', { metric: s.metric, value: valueText(tr, s.name, s.split, s.dataset), date: day(tr, s.at) }),
    );
  const did = plan.compared;
  out.push(
    t(did.dataset_open?.length ? 'plans.evidence.compared_open' : 'plans.evidence.compared', {
      runs: listed(tr, did.dataset_open ?? []),
      baselines: did.baselines.length,
      baselines_planned: did.baselines_planned,
      datasets: did.datasets.length,
      datasets_planned: did.datasets_planned,
    }),
  );
  if (did.one_side?.length) out.push(t('plans.evidence.one_side', { datasets: listed(tr, did.one_side) }));
  if (did.added_later?.length) out.push(t('plans.evidence.added_later', { names: listed(tr, did.added_later) }));
  if (did.dropped_later?.length) out.push(t('plans.evidence.dropped_later', { names: listed(tr, did.dropped_later) }));
  for (const [key, reasons] of [
    ['left_out', ['before_lock', 'not_selected']],
    ['set_aside', ['set_aside']],
    ['not_said', ['not_said']],
  ] as const) {
    const here = (plan.left_out ?? []).filter((r) => (reasons as readonly string[]).includes(r.reason));
    const why = (r: (typeof here)[number]) => (r.reason === 'set_aside' ? asideText(tr, r.why ?? '', r.at) : r.reason === 'before_lock' ? t('plans.why.before_lock') : '');
    if (here.length) out.push(t(`plans.evidence.${key}`, { runs: grouped(tr, here.map((r) => ({ run: r.run, why: why(r) }))) }));
  }
  if (plan.still_to_run?.length) out.push(t('plans.evidence.still_to_run', { items: parts(tr, plan.still_to_run.map((i) => openItem(tr, i))) }));
  for (const o of plan.other_metrics ?? []) {
    out.push(
      t(`plans.evidence.other_metric${o.difference === null ? '_open' : ''}`, {
        metric: o.metric,
        dataset: o.dataset,
        better: tr.label(`points.evidence.better.${o.better}`),
        method: num(o.method_mean),
        baseline: num(o.baseline_mean),
        difference: num(o.difference),
      }),
    );
    if (o.looks_percent) out.push(t('plans.numbers.looks_percent', { metric: o.metric, dataset: o.dataset, names: listed(tr, did.baselines) || t('points.evidence.arm.baseline') }));
  }
  return [...out, t('plans.evidence.limit')];
}

// -- what the server refuses ---------------------------------------------------------------------

export interface PlanProblem {
  field: string;
  code: string;
  limit?: number;
}

/** The entries of a `plan.invalid` answer; empty for any other error. */
export function planProblems(error: unknown): PlanProblem[] {
  return isApiError(error) && error.code === 'plan.invalid' && Array.isArray(error.details.errors) ? (error.details.errors as PlanProblem[]) : [];
}

export const problemText = ({ label }: Pick<Tr, 'label'>, p: PlanProblem) => label(`plans.problem.${p.code}`, { limit: p.limit ?? 0 });

// -- the plan as a form --------------------------------------------------------------------------

export const LISTS = ['metrics', 'baselines', 'datasets', 'ablations'] as const;
export type PlanList = (typeof LISTS)[number];
export const TEXTS = ['hypothesis', 'steps', 'success', 'stop', 'budget', 'limits'] as const;
export type PlanText = (typeof TEXTS)[number];

export interface PlanRow {
  /** Stays with the row while rows are added and removed. */
  id: number;
  name: string;
  better: 'higher' | 'lower' | null;
  note: string;
}

export type PlanFormState = Record<PlanText, string> &
  Record<PlanList, PlanRow[]> & {
    /** As typed. */
    seeds: string;
    noRandomness: boolean;
  };

let lastRow = 0;
export const newRow = (item?: Partial<PlanRow>): PlanRow => ({ name: '', better: null, note: '', ...item, id: ++lastRow });
const isBlank = (r: PlanRow) => !r.name.trim() && !r.note.trim() && r.better === null;

/** `plan` to edit; metrics, baselines and datasets start with one empty row, because locking needs one. */
export function formOf(plan: PlanContent): PlanFormState {
  const rows = (items: readonly PlannedItem[], open: boolean) => {
    const out = items.map((i) => newRow(i));
    return out.length || !open ? out : [newRow()];
  };
  return {
    hypothesis: plan.hypothesis,
    steps: plan.steps,
    success: plan.success,
    stop: plan.stop,
    budget: plan.budget,
    limits: plan.limits,
    metrics: rows(plan.metrics, true),
    baselines: rows(plan.baselines, true),
    datasets: rows(plan.datasets, true),
    ablations: rows(plan.ablations, false),
    seeds: typeof plan.seeds === 'number' ? String(plan.seeds) : '',
    noRandomness: plan.seeds === 'none',
  };
}

const filledRows = (form: PlanFormState, list: PlanList) => form[list].filter((r) => !isBlank(r));

/** The plan that `form` says. Rows left empty are not there; a number of seeds that is none goes out as typed, and the server says what is wrong. */
export function planOf(form: PlanFormState): PlanContent {
  const items = (list: PlanList) => filledRows(form, list).map(({ name, note }) => ({ name: name.trim(), note: note.trim() }));
  const text = Object.fromEntries(TEXTS.map((k) => [k, form[k].trim()])) as Record<PlanText, string>;
  const typed = form.seeds.trim();
  return {
    ...text,
    metrics: filledRows(form, 'metrics').map(({ name, better, note }) => ({ name: name.trim(), better, note: note.trim() })),
    baselines: items('baselines'),
    datasets: items('datasets'),
    ablations: items('ablations'),
    seeds: form.noRandomness ? 'none' : typed === '' ? null : /^\d+$/.test(typed) ? Number(typed) : (typed as unknown as number),
  };
}

const asText = (plan: PlanContent): string => {
  const items = (list: PlanList) => plan[list].map((i) => [i.name.trim(), i.note.trim(), list === 'metrics' ? (i as PlanContent['metrics'][number]).better : null]);
  return JSON.stringify([...TEXTS.map((k) => plan[k].trim()), plan.seeds, ...LISTS.map(items)]);
};
export const samePlan = (a: PlanContent, b: PlanContent): boolean => asText(a) === asText(b);

/** Field of the form for a path of the server: `metrics.1.name` → `metrics.<row id>.name`, `metrics` → its first row. */
export function formField(form: PlanFormState, path: string): string {
  const [group = '', index, part] = path.split('.');
  if (!(LISTS as readonly string[]).includes(group)) return group;
  const list = group as PlanList;
  const row = index === undefined ? form[list].find(isBlank) ?? form[list][0] : filledRows(form, list)[Number(index)];
  return row ? `${list}.${row.id}.${part ?? 'name'}` : list;
}

type Sized = Pick<PlanContent, 'baselines' | 'datasets' | 'ablations' | 'seeds'>;

/** "This plan asks for 7 results ..."; empty while that is not known. */
export function countText({ t }: Pick<Tr, 't'>, plan: Sized): string {
  if (!plan.baselines.length || !plan.datasets.length || !plan.seeds) return '';
  const each = typeof plan.seeds === 'number' ? plan.seeds : null;
  const counts = { methods: 1 + plan.baselines.length, datasets: plan.datasets.length, ablations: plan.ablations.length };
  const total = counts.methods * counts.datasets * (each ?? 1) + counts.ablations;
  return t(each ? 'plans.count' : 'plans.count_fixed', { total, seeds: each ?? 1, ...counts });
}

/** What the target venue expects of evidence and the plan does not provide for; empty when it does. */
export function targetText({ t }: Pick<Tr, 't'>, target: PlanPage['target'], name: string, plan: Sized): string[] {
  if (!target) return [];
  const seeds = typeof plan.seeds === 'number' ? plan.seeds : plan.seeds ? 0 : null;
  const few = seeds !== null && Math.max(seeds, 1) < target.min_seeds;
  const bare = target.ablation && !plan.ablations.length;
  if (!few && !bare) return [];
  return [
    t('plans.target.expects', { name, e: target.E_min, seeds: target.min_seeds, ablation: target.ablation ? 'yes' : 'no' }),
    ...(few ? [t('plans.target.seeds', { seeds })] : []),
    ...(bare ? [t('plans.target.no_ablation')] : []),
  ];
}
