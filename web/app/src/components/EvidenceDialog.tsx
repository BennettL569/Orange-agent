import { useEffect, useId, useRef, useState, type FormEvent } from 'react';
import { Link } from 'react-router';
import { isApiError, RIGOR_ITEMS, type EvidenceAssessment, type EvidenceRequest, type LedgerItem, type PlanPair, type Rigor, type ResearchPoint, type RunSummary, type WorkspaceId } from '@orange/sdk';
import { usePointLedger, usePreviewEvidence, useRecordEvidence, useRuns } from '../api/hooks';
import { usePlan, usePlanEvidence } from '../api/planHooks';
import { useExperiments } from '../api/runsHooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT, type Translator } from '../i18n/useT';
import { answerText, deviationText, evidenceLine, evidenceStanding, listed, NOTE_COUNTS, OPEN_ON_PLAN, valueText } from '../lib/plan';
import { EvidenceSummary } from './EvidenceSection';
import { useToast } from './Toasts';
import { Dialog, ErrorState, isStaleConflict, Loading, TONE_CLASSES, useErrorText } from './ui';

type Role = '' | 'method' | 'baseline' | 'ablation';
type Answer = '' | 'yes' | 'no';

function notPlannedReason({ t, tryT }: Pick<Translator, 't' | 'tryT'>, reason: string | null): string {
  if (reason === 'no_targets' || reason === 'disabled' || reason === 'unavailable') return t(`web.point.evidence_record.reason.${reason}`);
  return tryT(`web.points.assess.skip.${reason}`) ?? reason ?? '';
}

const MAX_VALUES = 4;
/** How long after the last change the plan is asked. */
const ASK_PLAN_MS = 400;

/** The items of the rigor checklist that an experiment plan answers. */
const ASKED_OF_PLAN: ReadonlySet<keyof Rigor> = new Set(['preregistered_metric', 'no_post_hoc_metric_swap']);

/** What a planned comparison is about, besides its metric. */
const whereOf = (pair: PlanPair) => JSON.stringify([pair.planned_baseline, pair.dataset]);

/** `value` once it has not changed for a while, else `null`. */
function useSettled(value: string | null): string | null {
  const [settled, setSettled] = useState<string | null>(null);
  useEffect(() => {
    const timer = setTimeout(() => setSettled(value), ASK_PLAN_MS);
    return () => clearTimeout(timer);
  }, [value]);
  return settled === value ? settled : null;
}

/**
 * What tells one run from another when choosing its role: the folder, the experiment, the seeds and, once a metric is
 * chosen, its values in the ledger (`R0003` alone says nothing). `other`: this run has the metric under another name.
 */
function runDetails(
  { t }: Pick<Translator, 't'>,
  run: RunSummary,
  title: string | undefined,
  entries: LedgerItem[],
  metric: string,
  split: string | undefined,
  other: { name: string; split: string | null } | undefined,
): string {
  const value = other ? { name: other.name, split: other.split ?? '' } : { name: metric, split };
  // only where its split is another one than the chosen one
  const named = other && value.split !== (split ?? '') ? valueText({ t }, value.name, value.split || t('points.evidence.no_split')) : value.name;
  const own = entries.filter((e) => e.run_id === run.id && e.name === value.name && (value.split === undefined || (e.split ?? '') === value.split));
  const seeds = [...new Set([...Object.values(run.seeds), ...own.map((e) => e.seed)].filter((s): s is number => typeof s === 'number'))].sort((a, b) => a - b);
  const values = own.slice(0, MAX_VALUES).map((e) => String(e.value));
  if (own.length > MAX_VALUES) values.push('…');
  return [
    run.folder ? t('plans.question.folder', { folder: run.folder }) : '',
    title ? `${run.experiment_id} ${title}` : run.experiment_id,
    seeds.length > 0 ? t('web.point.evidence_record.run_seeds', { seeds: seeds.join(', ') }) : '',
    metric === '' ? '' : own.length > 0 ? `${named} = ${values.join(', ')}` : t('web.point.evidence_record.run_no_metric'),
  ]
    .filter(Boolean)
    .join(' · ');
}

/**
 * Choose metric, direction, runs per arm and the rigor answers; preview (`dry_run`), then record. The
 * values always come from the evidence ledger: nothing numeric is typed here.
 */
export function EvidenceDialog({ ws, point, onClose }: { ws: WorkspaceId; point: ResearchPoint; onClose: () => void }) {
  const tr = useT();
  const { t, label } = tr;
  const toast = useToast();
  const errorText = useErrorText();
  const runs = useRuns(ws, point.id);
  const ledger = usePointLedger(ws, point.id);
  const experiments = useExperiments(ws);
  const preview = usePreviewEvidence(ws, point.id);
  const record = useRecordEvidence(ws, point.id);
  const { readOnly, hint } = useReadOnly(ws);
  const [metric, setMetric] = useState('');
  // undefined leaves the split unspecified. The empty string explicitly selects unsplit entries.
  const [selectedSplit, setSplit] = useState<string>();
  const [better, setBetter] = useState<'' | 'higher' | 'lower'>('');
  const [roles, setRoles] = useState<Record<string, Role>>({});
  const [answers, setAnswers] = useState<Partial<Record<keyof Rigor, Answer>>>({});
  const [notes, setNotes] = useState<Partial<Record<keyof Rigor, string>>>({});
  const [where, setWhere] = useState('');
  /** Items the user answers although the plan has an answer. */
  const [own, setOwn] = useState<Partial<Record<keyof Rigor, boolean>>>({});
  const view = usePlan(ws, point.id).data;
  const plan = view?.current && !view.archived ? view : null;
  const pairs = plan?.comparison?.pairs ?? [];
  const snapshot = preview.data;
  const result = snapshot?.result;
  const failure = preview.error ?? record.error;
  const id = useId();

  const entries = ledger.data?.items ?? [];
  const planned = new Map(pairs.filter((p) => where === '' || whereOf(p) === where).map((p) => [p.metric, p.planned_metric]));
  /** Runs that have the chosen metric under another name: the evidence uses them too, as the user said. */
  const renamed = Object.assign({}, ...pairs.filter((p) => p.metric === metric).map((p) => p.renamed)) as PlanPair['renamed'];
  /** Runs without a value of the chosen planned metric: perhaps only the name is another one. */
  const absent = plan?.comparison?.deviations.filter((d) => d.kind === 'metric_absent' && d.metric === planned.get(metric)) ?? [];
  /** Planned comparisons with results on both sides and no value to compare: not in the list, and the plan page says why. */
  const has = (kind: string, name: string, dataset: string | null) => plan?.comparison?.items.some((i) => i.kind === kind && i.name === name && i.dataset === dataset && i.got > 0);
  const notOffered = (plan?.comparison?.items ?? []).filter(
    (i) => i.kind === 'baseline' && i.got > 0 && has('method', '', i.dataset) && !pairs.some((p) => p.planned_baseline === i.name && p.dataset === i.dataset),
  );
  const metrics = [...planned.keys(), ...[...new Set(entries.map((e) => e.name))].sort().filter((m) => !planned.has(m))];
  const splits = [...new Set(entries.filter((e) => e.name === metric).map((e) => e.split ?? ''))].sort();
  const split = splits.length > 1 ? selectedSplit : undefined;
  const picked = (role: Role) => Object.keys(roles).filter((r) => roles[r] === role).sort();

  /** Reset detaches the mutation observer, so a late response cannot revive an edited preview. */
  const changed = <T,>(set: (v: T) => void) => (v: T) => {
    set(v);
    preview.reset();
    if (record.isError) record.reset();
  };

  /** A planned comparison fills in the direction, the data split and the role of each run; all of it can be changed. */
  const fillIn = (here: readonly PlanPair[], nextMetric: string, pair: PlanPair | undefined) => {
    changed(setMetric)(pair?.metric ?? nextMetric);
    setSplit(pair?.split ?? undefined);
    if (pair) setBetter(pair.better);
    // the direction of a planned metric says nothing about another value
    else if (nextMetric !== metric && pairs.some((p) => whereOf(p) === where && p.metric === metric)) setBetter('');
    // without a planned metric the roles are those of this comparison all the same
    const runs = pair ?? here[0];
    if (runs) setRoles(Object.fromEntries((['method', 'baseline', 'ablation'] as const).flatMap((role) => runs[role].map((run) => [run, role]))));
  };
  const compareWith = (next: string) => {
    const here = pairs.filter((p) => whereOf(p) === next);
    const name = pairs.find((p) => p.metric === metric)?.planned_metric;
    setWhere(next);
    fillIn(here, metric, here.find((p) => p.metric === metric) ?? here.find((p) => p.planned_metric === name) ?? (metric === '' && here.length === 1 ? here[0] : undefined));
  };
  // the only planned comparison is what the evidence is about; once, and not over something already chosen
  const only = new Set(pairs.map(whereOf)).size === 1 ? whereOf(pairs[0]!) : null;
  const started = useRef(false);
  useEffect(() => {
    if (only === null || started.current) return;
    started.current = true;
    if (metric === '' && where === '' && Object.keys(roles).length === 0) compareWith(only);
  });
  const chooseMetric = (next: string) => {
    const here = pairs.filter((p) => whereOf(p) === where);
    fillIn(here, next, here.find((p) => p.metric === next));
  };

  const body = (): EvidenceRequest => ({
    metric,
    better: better as 'higher' | 'lower',
    method: picked('method'),
    baseline: picked('baseline'),
    ablation: picked('ablation'),
    ...(split !== undefined ? { split } : {}),
    rigor: Object.fromEntries(RIGOR_ITEMS.map((i) => [i, answers[i] ? answers[i] === 'yes' : null])),
    rigor_notes: Object.fromEntries(RIGOR_ITEMS.filter((i) => notes[i]?.trim()).map((i) => [i, notes[i]!.trim()])),
  });
  const ready = metric !== '' && better !== '' && picked('method').length > 0 && picked('baseline').length > 0;
  // what the plan itself says, without the user's answers: it stands in their place as soon as the runs are chosen
  const asked = ready && plan ? JSON.stringify({ ...body(), rigor: {}, rigor_notes: {} }) : null;
  const settled = useSettled(asked);
  const early = usePlanEvidence(ws, point.id, settled === null ? null : (JSON.parse(settled) as EvidenceRequest));
  const fromPlan = settled !== null && !early.isError ? early.data?.evidence : undefined;
  const asking = asked !== null && !fromPlan && !early.isError;

  const submitPreview = (e: FormEvent) => {
    e.preventDefault();
    if (!ready || record.isPending) return;
    record.reset();
    preview.mutate(body());
  };

  const announce = (a: EvidenceAssessment) =>
    toast.push(
      a.planned
        ? { kind: 'success', message: t('web.point.evidence_record.assessing', { id: point.id, count: a.targets.length }) }
        : { kind: 'warning', message: t('web.point.evidence_record.not_assessed', { reason: notPlannedReason(tr, a.reason) }) },
    );

  const save = () => {
    if (readOnly || !snapshot || preview.isPending || record.isPending) return;
    record.mutate(
      { ...snapshot.request, revision: snapshot.revision, plan_seq: snapshot.plan_seq },
      {
        onSuccess: ({ assessment }) => {
          toast.push({ kind: 'success', message: t('web.point.evidence_record.done', { evidence: evidenceLine(tr, snapshot.result.evidence) }) });
          announce(assessment);
          onClose();
        },
        onError: preview.reset,
      },
    );
  };

  const refused =
    isApiError(failure) && failure.code === 'point.evidence_runs_refused' ? ((failure.details.runs ?? []) as { run: string; reason: string }[]) : [];
  const status = (s: string) => label(`points.status.${s}`);
  /** A point keeps one record: the one that recording would replace. */
  const before = point.experiment_evidence;
  const replaces = before && t('points.evidence.replaces', { evidence: evidenceLine(tr, before) });

  return (
    <Dialog
      open
      onClose={onClose}
      title={t('web.point.evidence_record.button')}
      footer={
        <>
          <button type="button" className="btn" onClick={onClose}>
            {t('common.cancel')}
          </button>
          <button type="submit" form={id} className="btn" disabled={!ready || preview.isPending || record.isPending} aria-busy={preview.isPending}>
            {t('web.point.evidence_record.preview')}
          </button>
          <button type="button" className="btn btn-primary" onClick={save} disabled={!result || preview.isPending || record.isPending || readOnly} title={readOnly ? hint : undefined} aria-busy={record.isPending}>
            {t('web.point.evidence_record.record')}
          </button>
        </>
      }
    >
      {runs.isError || ledger.isError ? (
        <ErrorState error={runs.error ?? ledger.error} />
      ) : !runs.data || !ledger.data ? (
        <Loading />
      ) : runs.data.length === 0 ? (
        <p className="text-sm">{t('web.point.evidence_record.no_runs')}</p>
      ) : (
        <form id={id} onSubmit={submitPreview} className="grid grid-cols-1 gap-3 text-sm break-words">
          <p className="muted">{t('web.point.evidence_record.intro')}</p>
          <p className={replaces ? `rounded-md border px-3 py-2 ${TONE_CLASSES.warning}` : 'muted'} data-testid="evidence-one">
            {replaces ?? t('points.evidence.one')}
          </p>
          {pairs.length > 0 && (
            <div className="grid gap-1">
              <label className="label" htmlFor={`${id}-where`}>{t('web.point.evidence_record.compare_with')}</label>
              <select id={`${id}-where`} className="input" aria-describedby={`${id}-where-hint`} value={where} onChange={(e) => compareWith(e.target.value)}>
                <option value="">{t('web.point.evidence_record.by_hand')}</option>
                {[...new Map(pairs.map((p) => [whereOf(p), listed(tr, [p.planned_baseline, p.dataset])]))].map(([value, text]) => (
                  <option key={value} value={value}>
                    {text}
                  </option>
                ))}
              </select>
              <p id={`${id}-where-hint`} className="muted text-xs">{t('web.point.evidence_record.compare_hint')}</p>
            </div>
          )}
          {notOffered.length > 0 && (
            <p className="text-xs" data-testid="evidence-not-offered">
              {t('web.point.evidence_record.not_offered', { pairs: notOffered.map((i) => valueText(tr, i.name, i.dataset)).join(t('plans.answer.runs_separator')) })}{' '}
              <Link className="underline" to={`/w/${encodeURIComponent(ws)}/points/${point.id}/plan`} onClick={onClose}>{t('web.point.evidence_record.open_plan')}</Link>
            </p>
          )}
          <label className="grid gap-1">
            <span className="label">{t('web.point.evidence_record.metric')}</span>
            <select className="input" value={metric} onChange={(e) => chooseMetric(e.target.value)}>
              <option value="">—</option>
              {metrics.map((m) => (
                <option key={m} value={m}>
                  {planned.has(m) ? t('web.point.evidence_record.planned_metric', { metric: valueText(tr, planned.get(m)!, planned.get(m) !== m && m) }) : m}
                </option>
              ))}
            </select>
          </label>
          {splits.length > 1 && (
            <label className="grid gap-1">
              <span className="label">{t('web.point.evidence_record.split')}</span>
              <select className="input" value={split === undefined ? '' : `=${split}`} onChange={(e) => changed(setSplit)(e.target.value ? e.target.value.slice(1) : undefined)}>
                <option value="">—</option>
                {splits.map((s) => (
                  <option key={s} value={`=${s}`}>
                    {s || t('web.point.evidence_record.no_split')}
                  </option>
                ))}
              </select>
            </label>
          )}
          <label className="grid gap-1">
            <span className="label">{t('web.point.evidence_record.direction')}</span>
            <select className="input" value={better} onChange={(e) => changed(setBetter)(e.target.value as '' | 'higher' | 'lower')}>
              <option value="">—</option>
              <option value="higher">{label('points.evidence.better.higher')}</option>
              <option value="lower">{label('points.evidence.better.lower')}</option>
            </select>
          </label>
          <fieldset className="grid gap-1">
            <legend className="label">{t('web.point.evidence_record.runs')}</legend>
            {runs.data.map((r) => (
              <label key={r.id} className="flex items-center justify-between gap-2">
                <span className="min-w-0">
                  <span className="font-mono">{r.id}</span>
                  <span id={`${id}-${r.id}`} className="muted block break-words text-xs">
                    {runDetails(tr, r, experiments.data?.find((e) => e.id === r.experiment_id)?.title, entries, metric, split, renamed[r.id])}
                  </span>
                </span>
                <select className="input w-auto max-w-[60%] shrink-0" aria-label={r.id} aria-describedby={`${id}-${r.id}`} value={roles[r.id] ?? ''} disabled={r.mark === 'void'} onChange={(e) => { setWhere(''); changed(setRoles)({ ...roles, [r.id]: e.target.value as Role }); }}>
                  <option value="">{t(r.mark === 'void' ? 'web.point.evidence_record.void' : 'web.point.evidence_record.unused')}</option>
                  {(['method', 'baseline', 'ablation'] as const).map((role) => (
                    <option key={role} value={role}>
                      {label(`points.evidence.arm.${role}`)}
                    </option>
                  ))}
                </select>
              </label>
            ))}
            {absent.map((d) => (
              <p key={d.runs.join()} className="text-xs" data-testid="evidence-absent">
                {deviationText(tr, d)}{' '}
                <Link to={`/w/${encodeURIComponent(ws)}/points/${point.id}/plan#values`} onClick={onClose}>{t('web.plan.values.say', { metric: d.metric })}</Link>
              </p>
            ))}
          </fieldset>
          <fieldset className="grid gap-2">
            <legend className="label">{label('points.view.heading.rigor')}</legend>
            {RIGOR_ITEMS.map((item) => {
              const answer = fromPlan?.plan?.answers[item];
              // the user's answer counts where the plan cannot tell, with a note against some of its "no", and as a "no" against its "yes"
              const firm = answer?.answer === 'no' && !NOTE_COUNTS.includes(answer.reason);
              const noteText = t(`web.point.evidence_record.note${answer?.answer === 'no' && !firm ? '_needed' : ''}`, { item: label(`points.rigor.${item}`) });
              const mine = !firm && (!answer || answer.answer !== 'yes' || own[item] || Boolean(answers[item] || notes[item]));
              return (
                <div key={item} className="grid gap-1" data-testid={`rigor-${item}`}>
                  <div className="flex items-center justify-between gap-2">
                    <label htmlFor={`${id}-${item}`}>{label(`points.rigor.${item}`)}</label>
                    {mine && (
                      <select id={`${id}-${item}`} className="input w-40" value={answers[item] ?? ''} onChange={(e) => changed(setAnswers)({ ...answers, [item]: e.target.value as Answer })}>
                        <option value="">{t('web.point.evidence_record.unanswered')}</option>
                        <option value="yes">{t('web.point.evidence_record.passed')}</option>
                        <option value="no">{t('web.point.evidence_record.failed')}</option>
                      </select>
                    )}
                  </div>
                  {answer && fromPlan && (
                    <p className="text-xs" data-testid={`plan-answer-${item}`}>
                      {answerText(tr, fromPlan, item)}{' '}
                      {OPEN_ON_PLAN.includes(answer.reason) && (
                        <Link to={`/w/${encodeURIComponent(ws)}/points/${point.id}/plan${answer.reason === 'metric_not_in_plan' ? '#values' : ''}`} onClick={onClose}>
                          {t('web.point.evidence_record.open_plan')}
                        </Link>
                      )}
                      {!firm && !mine && (
                        <button type="button" className="btn btn-sm btn-ghost" onClick={() => setOwn({ ...own, [item]: true })}>
                          {t('web.point.evidence_record.answer_myself')}
                        </button>
                      )}
                    </p>
                  )}
                  {asking && ASKED_OF_PLAN.has(item) && <p className="muted text-xs">{t('web.point.evidence_record.asking_plan')}</p>}
                  {mine && (
                    <input
                      className="input w-full text-xs"
                      aria-label={noteText}
                      placeholder={noteText}
                      maxLength={500}
                      value={notes[item] ?? ''}
                      onChange={(e) => changed(setNotes)({ ...notes, [item]: e.target.value })}
                    />
                  )}
                </div>
              );
            })}
          </fieldset>
          {result && (
            <div className="grid gap-2 rounded-md border border-line p-3" data-testid="evidence-preview">
              <EvidenceSummary ws={ws} pid={point.id} evidence={result.evidence} />
              <p>
                {result.status.from === result.status.to
                  ? t('web.point.evidence_record.status_same', { status: status(result.status.from) })
                  : t('web.point.evidence_record.status_change', { from: status(result.status.from), to: status(result.status.to) })}
              </p>
              <p className={result.passes ? 'font-medium' : ''} data-testid="evidence-standing">{t(`points.evidence.${evidenceStanding(result.evidence)}`)}</p>
              {replaces && <p data-testid="evidence-replaces">{replaces}</p>}
              {result.evidence.e_score < 3 && <p className={`rounded border px-3 py-1.5 text-xs ${TONE_CLASSES.warning}`}>{label('points.evidence.lowers_verdict')}</p>}
            </div>
          )}
          {failure !== null && (
            <div role="alert" className={`rounded-md border px-3 py-2 ${TONE_CLASSES.danger}`}>
              <p>{isStaleConflict(failure) ? t('web.points.conflict') : errorText(failure)}</p>
              {refused.length > 0 && (
                <ul className="list-disc pl-5">
                  {refused.map((r) => (
                    <li key={r.run}>
                      <span className="font-mono">{r.run}</span> {label(`points.evidence.run_reason.${r.reason}`)}
                    </li>
                  ))}
                </ul>
              )}
            </div>
          )}
        </form>
      )}
    </Dialog>
  );
}
