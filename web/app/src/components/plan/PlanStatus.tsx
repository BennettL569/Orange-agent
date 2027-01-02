import { Link } from 'react-router';
import type { ResearchPoint, WorkspaceId } from '@orange/sdk';
import { useRuns } from '../../api/hooks';
import { usePlan } from '../../api/planHooks';
import { useReadOnly } from '../../api/useReadOnly';
import { useT } from '../../i18n/useT';
import { fieldsText, listed, sentences } from '../../lib/plan';
import { ErrorState } from '../ui';

/** From here on somebody works on the point, so a plan is offered in a sentence and not only as a link. */
const AT_WORK: ReadonlySet<string> = new Set(['selected', 'in_progress', 'completed']);

/** How far the experiment plan of the point is, in one line, and the way to it. */
export function PlanStatus({ ws, point: p }: { ws: WorkspaceId; point: ResearchPoint }) {
  const tr = useT();
  const { t, formatDate } = tr;
  const plan = usePlan(ws, p.id, p.status !== 'draft');
  const runs = useRuns(ws, p.id).data;
  const { readOnly } = useReadOnly(ws);
  const view = plan.data;
  if (!view) return plan.isError ? <ErrorState error={plan.error} onRetry={() => void plan.refetch()} /> : null;
  const to = `/w/${encodeURIComponent(ws)}/points/${p.id}/plan`;
  const hasPlan = view.draft !== null || view.current !== null;
  const closed = view.archived || readOnly;
  if (!hasPlan && (closed || !(AT_WORK.has(p.status) || runs?.length)))
    return closed ? null : (
      <p className="text-xs">
        <Link to={to}>{t('web.plan.status.write_link')}</Link>
      </p>
    );

  const found = view.comparison;
  let text: string[];
  if (view.current) {
    text = [t('web.plan.version_line', { version: view.current.version, date: formatDate(view.current.locked_at, { year: 'numeric', month: 'short', day: 'numeric' }) })];
    if (!found) text.push(t('plans.compare.unreadable'));
    else if (!found.runs.length) text.push(t('web.plan.results.none'));
    else {
      text.push(t('web.plan.status.got', { got: found.got, wanted: found.wanted }));
      if (found.deviations.length) text.push(t('web.plan.status.deviations', { n: found.deviations.length }));
      if (found.questions.length && !view.archived) text.push(t('web.plan.status.questions', { n: found.questions.length }));
    }
  } else if (view.draft)
    text = [
      t('web.plan.status.draft', { time: formatDate(view.draft_saved_at!) }),
      view.missing.length ? t('web.plan.status.needed', { fields: fieldsText(tr, view.missing, view.draft) }) : t('web.plan.status.ready'),
    ];
  else text = [t('web.plan.status.none')];

  return (
    <div className="flex flex-wrap items-center justify-between gap-2 rounded-md border border-stone-200 px-3 py-2 text-sm dark:border-stone-700" data-testid="plan-status">
      <p className="min-w-0 flex-1 basis-48">{sentences(tr, text)}</p>
      <Link className="btn btn-sm" to={to}>
        {t(closed || view.current ? 'web.plan.status.open' : view.draft ? 'web.plan.status.continue' : 'web.plan.status.write')}
      </Link>
    </div>
  );
}

/** Where the card's own success and stop criteria stood: the plan in force says it now. `fields`: they can still be
 * edited here, so the sentence says which ones it means. */
export function ReplacedByPlan({ ws, pid, fields }: { ws: WorkspaceId; pid: string; fields?: readonly string[] }) {
  const tr = useT();
  const version = usePlan(ws, pid).data?.current?.version;
  if (version === undefined) return null;
  const text = fields ? tr.t('web.plan.status.replaced_here', { fields: listed(tr, fields), version }) : tr.t('web.plan.status.replaced', { version });
  return <Link to={`/w/${encodeURIComponent(ws)}/points/${pid}/plan`}>{text}</Link>;
}
