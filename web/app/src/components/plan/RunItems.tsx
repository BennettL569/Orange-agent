import { useState } from 'react';
import { Link } from 'react-router';
import type { MatchPlanRequest, PlanPage, PlanRun, WorkspaceId } from '@orange/sdk';
import { useRuns } from '../../api/hooks';
import { useExperiments } from '../../api/runsHooks';
import type { PlanWrites } from '../../api/planHooks';
import { useT } from '../../i18n/useT';
import { hasName, itemText, listed, notCounted, someListed, startText } from '../../lib/plan';
import { isStaleConflict } from '../ui';
import { PlanFailure, useChange } from './PlanFailure';

type Kind = 'method' | 'baseline' | 'ablation' | 'none';
interface Said {
  kind: Kind;
  name: string;
  /** `null`: as the run itself says. */
  datasets: string[] | null;
  why: string;
}

/** What each run is in the plan. Nothing is sent before "Save", and then only the runs that were changed. */
export function RunItems({ ws, view, writes, disabled }: { ws: WorkspaceId; view: PlanPage; writes: PlanWrites; disabled: boolean }) {
  const tr = useT();
  const { t } = tr;
  const runs = useRuns(ws, view.point_id).data;
  const experiments = useExperiments(ws).data;
  /** What was chosen and not saved yet, and the number of the plan it was chosen from. `null`: forget what was said. */
  const [draft, setDraft] = useState<{ seq: number; runs: Record<string, Said | null> } | null>(null);
  const changed = draft?.runs ?? {};
  const change = useChange();
  const setChanged = (next: (now: Record<string, Said | null>) => Record<string, Said | null>) =>
    setDraft((now) => {
      const runs = next(now?.runs ?? {});
      return Object.keys(runs).length ? { seq: now?.seq ?? view.plan_seq, runs } : null;
    });
  const plan = view.current!.plan;
  const datasets = plan.datasets.map((d) => d.name);
  // a run that cannot count whatever it is (void, failed, a second copy) is not asked about
  const shown = view.comparison!.runs.filter((r) => r.not_counted === null || r.not_counted === 'other_dataset');
  const sources = new Map(view.comparison!.questions.flatMap((q) => q.sources).map((s) => [s.run, s]));
  /** Runs that name a dataset outside the plan. */
  const elsewhere = new Set(view.comparison!.deviations.flatMap((d) => (d.kind === 'other_dataset' ? d.runs : [])));
  const experimentOf = (rid: string) => runs?.find((r) => r.id === rid)?.experiment_id;
  const off = disabled || change.busy;

  const savedOf = (r: PlanRun): Said | null => {
    if (r.kind === null) return null;
    const said = view.runs[r.run];
    const before = said?.datasets?.filter((d) => hasName(datasets, d)) ?? [];
    return { kind: r.kind, name: r.name, datasets: before.length ? before : null, why: said?.why === 'before_plan' ? '' : (said?.why ?? '') };
  };
  const nowOf = (r: PlanRun): Said | null => (r.run in changed ? changed[r.run]! : savedOf(r));
  const put = (rid: string, next: Said | null) => setChanged((now) => ({ ...now, [rid]: next }));
  const choose = (r: PlanRun, value: string) => {
    const now = nowOf(r);
    if (value === '') {
      // only what the user said can be taken back; what the run itself says stays
      if (view.runs[r.run]) return put(r.run, null);
      return setChanged(({ [r.run]: _gone, ...rest }) => rest);
    }
    const [kind, name] = JSON.parse(value) as [Kind, string];
    put(r.run, { kind, name, datasets: kind === 'none' ? null : (now?.datasets ?? null), why: kind === 'none' ? (now?.why ?? '') : '' });
  };
  /** The other runs of the experiment that are now what this run was: the sides of a comparison are in one experiment. */
  const alike = (r: PlanRun, next: Said): string[] => {
    const had = savedOf(r);
    const experiment = experimentOf(r.run);
    if (experiment === undefined) return [];
    return shown
      .filter((o) => {
        const now = nowOf(o);
        if (o.run === r.run || experimentOf(o.run) !== experiment || now?.kind !== had?.kind || now?.name !== had?.name) return false;
        if (JSON.stringify(now) === JSON.stringify(next)) return false;
        // a dataset does not go over another one that the run has
        return next.datasets === null || (now?.datasets == null && o.not_counted === r.not_counted && o.datasets.join('\n') === r.datasets.join('\n'));
      })
      .map((o) => o.run);
  };

  const save = () => {
    const body: NonNullable<MatchPlanRequest['runs']> = Object.fromEntries(
      Object.entries(changed).map(([rid, said]) => [rid, said && (said.kind === 'none' ? { kind: said.kind, why: said.why } : { kind: said.kind, name: said.name, datasets: said.datasets })]),
    );
    const send = () =>
      writes.match({ runs: body }, draft!.seq).catch((error: unknown) => {
        // answered elsewhere since: the page shows that, and nothing goes over it
        if (isStaleConflict(error)) setDraft(null);
        throw error;
      });
    void change.run(send).then((done) => done && setDraft(null));
  };

  return (
    <div className="grid grid-cols-1 gap-3 text-sm">
      <div className="overflow-x-auto">
        <table className="data-table">
          <thead>
            <tr>
              <th scope="col">{t('web.plan.runs.run')}</th>
              <th scope="col">{t('web.plan.runs.item')}</th>
            </tr>
          </thead>
          <tbody>
            {shown.map((r) => {
              const now = nowOf(r);
              const run = runs?.find((x) => x.id === r.run);
              const title = experiments?.find((e) => e.id === run?.experiment_id)?.title;
              const seeds = [...new Set(Object.values(run?.seeds ?? {}).filter((s) => typeof s === 'number'))];
              const value = now === null ? '' : JSON.stringify([now.kind, now.name]);
              const choices: [string, string][] = [
                [JSON.stringify(['method', '']), itemText(tr, 'method', '')],
                ...plan.baselines.map((b): [string, string] => [JSON.stringify(['baseline', b.name]), t('web.plan.runs.baseline', { name: b.name })]),
                ...plan.ablations.map((a): [string, string] => [JSON.stringify(['ablation', a.name]), itemText(tr, 'ablation', a.name)]),
                [JSON.stringify(['none', '']), t('web.plan.runs.none')],
              ];
              const same = now && r.run in changed ? alike(r, now) : [];
              const noDataset = r.datasets.length === 0 && r.not_counted === null;
              // an ablation counts on any dataset; the others are asked also when one dataset is planned and it is open whether they used it
              const open = (noDataset && now?.kind !== 'ablation') || r.not_counted === 'other_dataset' || elsewhere.has(r.run);
              const asked = now !== null && now.kind !== 'none' && (datasets.length > 1 || open);
              const sets = [...datasets.map((d) => [d]), ...(datasets.length > 1 ? [datasets] : [])];
              if (now?.datasets && !sets.some((s) => JSON.stringify(s) === JSON.stringify(now.datasets))) sets.push(now.datasets);
              return (
                <tr key={r.run} data-testid={`plan-run-${r.run}`}>
                  <th scope="row" className="font-normal">
                    <Link className="font-mono" to={`/w/${encodeURIComponent(ws)}/runs/${r.run}`}>{r.run}</Link>
                    <span className="muted block text-xs">
                      {[
                        run?.folder && t('plans.question.folder', { folder: run.folder }),
                        run && [run.experiment_id, title].filter(Boolean).join(' '),
                        seeds.length > 0 && t('web.point.evidence_record.run_seeds', { seeds: seeds.join(', ') }),
                        run?.started_at && startText(tr, run.started_at, run.start_check),
                      ].filter(Boolean).join(' · ')}
                    </span>
                    {sources.get(r.run)?.label && !(r.run in changed) && <span className="block text-xs text-amber-800 dark:text-amber-200">{t('plans.question.label', { label: sources.get(r.run)!.label })}</span>}
                    {r.not_counted && !(r.run in changed) && <span className="block text-xs text-amber-800 dark:text-amber-200">{t('web.plan.runs.not_counted', { why: notCounted(tr, r.not_counted) })}</span>}
                  </th>
                  <td>
                    <div className="grid min-w-44 gap-1.5">
                      <select className="input" aria-label={t('web.plan.runs.item_aria', { run: r.run })} value={value} data-open={value === '' || undefined} disabled={off} onChange={(e) => choose(r, e.target.value)}>
                        <option value="">{t('web.plan.runs.not_said')}</option>
                        {choices.map(([v, text]) => (
                          <option key={v} value={v}>{text}</option>
                        ))}
                      </select>
                      {asked && (
                        <select
                          className="input"
                          aria-label={t('web.plan.runs.dataset_aria', { run: r.run })}
                          value={now.datasets ? JSON.stringify(now.datasets) : ''}
                          data-open={(noDataset && !now.datasets) || undefined}
                          disabled={off}
                          onChange={(e) => put(r.run, { ...now, datasets: e.target.value ? (JSON.parse(e.target.value) as string[]) : null })}
                        >
                          <option value="">{r.datasets.length && !view.runs[r.run]?.datasets && !elsewhere.has(r.run)
                              ? t('web.plan.runs.dataset_own', { datasets: listed(tr, r.datasets) })
                              : t(noDataset ? 'web.plan.runs.dataset_not_said' : 'web.plan.runs.dataset_as_run')}</option>
                          {sets.map((s) => (
                            <option key={s.join('\n')} value={JSON.stringify(s)}>{listed(tr, s)}</option>
                          ))}
                        </select>
                      )}
                      {now?.kind === 'none' && (
                        <input className="input" aria-label={t('web.plan.runs.why_aria', { run: r.run })} placeholder={t('web.plan.runs.why')} value={now.why} disabled={off} onChange={(e) => put(r.run, { ...now, why: e.target.value })} />
                      )}
                      {same.length > 0 && (
                        <button type="button" className="btn btn-sm justify-self-start text-left" disabled={off} onClick={() => setChanged((all) => ({ ...all, ...Object.fromEntries(same.map((rid) => [rid, now])) }))}>
                          {t('web.plan.runs.same', { runs: someListed(tr, same) })}
                        </button>
                      )}
                    </div>
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      </div>
      <PlanFailure error={change.failure} />
      <div className="flex flex-wrap items-center gap-2" hidden={view.archived}>
        <button type="button" className="btn btn-primary btn-sm" disabled={off || Object.keys(changed).length === 0} aria-busy={change.busy} onClick={save}>
          {t('web.plan.runs.save')}
        </button>
        {Object.keys(changed).length > 0 && <span className="muted text-xs">{t('web.plan.runs.unsaved', { n: Object.keys(changed).length })}</span>}
      </div>
    </div>
  );
}
