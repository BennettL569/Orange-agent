import { useState, type ReactNode } from 'react';
import { Link, useLocation, useParams, useSearchParams } from 'react-router';
import type { ExperimentEvidence, PlanPage, ResearchPoint, WorkspaceId } from '@orange/sdk';
import { usePoint, usePointAction } from '../api/hooks';
import { usePlan, usePlanWrites } from '../api/planHooks';
import { useReadOnly } from '../api/useReadOnly';
import { EvidenceDialog } from '../components/EvidenceDialog';
import { EVIDENCE_CLOSED } from '../components/EvidenceSection';
import { ImportRunDialog } from '../components/ImportRunDialog';
import { PlanForm } from '../components/plan/PlanForm';
import { PlanResults, PlanVersions } from '../components/plan/PlanResults';
import { PlanSheet } from '../components/plan/PlanSheet';
import { useToast } from '../components/Toasts';
import { EmptyState, ErrorState, Loading, NotCurrentNotice, TONE_CLASSES, useErrorText } from '../components/ui';
import { useT } from '../i18n/useT';
import { evidenceLine, evidenceStanding, listed, sentences, sinceText } from '../lib/plan';
import { usePageTitle } from '../lib/usePageTitle';
import { useClient } from '../services';

/** The experiment plan of a point: written here, carried out by a person, and compared with what comes back. */
export function PointPlanPage() {
  const { ws = '', pid = '' } = useParams();
  const { t } = useT();
  const point = usePoint(ws, pid);
  const plan = usePlan(ws, pid);
  usePageTitle(`${t('web.plan.title')} ${pid}`, ws);
  // once there is a page, a failing refresh must not take a half written plan away
  if (point.data && plan.data)
    return (
      <>
        {plan.isError && <NotCurrentNotice error={plan.error} onRetry={() => void plan.refetch()} className="mb-4 print:hidden" />}
        <Plan key={`${ws}/${pid}`} ws={ws} point={point.data} view={plan.data} refetch={async () => (await plan.refetch()).data} />
      </>
    );
  const failed = [point, plan].find((query) => query.isError);
  return failed ? <ErrorState error={failed.error} onRetry={() => void failed.refetch()} /> : <Loading />;
}

function Plan({ ws, point: p, view, refetch }: { ws: WorkspaceId; point: ResearchPoint; view: PlanPage; refetch: () => Promise<PlanPage | undefined> }) {
  const { t } = useT();
  const [params, setParams] = useSearchParams();
  const writes = usePlanWrites(ws, p.id);
  const { readOnly } = useReadOnly(ws);
  const base = `/w/${encodeURIComponent(ws)}/points/${p.id}`;
  const asked = params.get('version');
  const old = asked !== null && Number(asked) !== view.current?.version ? asked : null;
  const mayWrite = !view.archived && !readOnly;
  const due = mayWrite && (view.current === null || params.has('edit'));
  /** Where the form holds text that is not saved: it stays there, whatever is done to the plan elsewhere, until the user goes on. */
  const { key } = useLocation();
  const [held, setHeld] = useState<string | null>(null);
  const writing = old === null && (due || held === key);

  return (
    <article aria-labelledby="plan-title" className="grid grid-cols-1 gap-5 break-words">
      <header className="grid gap-2 print:hidden">
        <nav aria-label={t('web.common.breadcrumb')} className="text-sm">
          <Link to={base}>← {p.id} {p.title}</Link>
        </nav>
        <h1 id="plan-title" className="text-2xl leading-tight sm:text-3xl">{t('web.plan.title')}</h1>
        <p className="muted text-sm">{t('plans.never_runs')}</p>
        {view.archived && <p className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`}>{t('plans.note.archived')}</p>}
      </header>
      {old !== null ? (
        view.versions.some((v) => String(v.version) === old) ? (
          <>
            <p className={`rounded-md border px-3 py-2 text-sm print:hidden ${TONE_CLASSES.warning}`}>
              {t('web.plan.versions.old', { version: old, current: view.versions.length })} <Link to={`${base}/plan`}>{t('web.plan.versions.open_current')}</Link>
            </p>
            <SheetActions ws={ws} pid={p.id} version={Number(old)} />
            <Sheet open><PlanSheet ws={ws} pid={p.id} version={Number(old)} /></Sheet>
          </>
        ) : (
          <EmptyState>{t('web.plan.versions.unknown', { version: old })}</EmptyState>
        )
      ) : writing ? (
        <PlanForm ws={ws} view={view} writes={writes} refetch={refetch} closed={!mayWrite} onUnsaved={(unsaved) => (unsaved ? setHeld(key) : due && setHeld(null))} onClose={() => setParams({}, { replace: true })} />
      ) : view.current ? (
        <Locked ws={ws} point={p} view={view} writes={writes} base={`${base}/plan`} onEdit={() => setParams({ edit: '1' })} />
      ) : view.draft ? (
        <Sheet open><PlanSheet ws={ws} pid={p.id} version="draft" /></Sheet>
      ) : (
        <EmptyState>{t('web.plan.none')}</EmptyState>
      )}
    </article>
  );
}

/** The plan in force: results first, the sheet below. */
function Locked({ ws, point: p, view, writes, base, onEdit }: { ws: WorkspaceId; point: ResearchPoint; view: PlanPage; writes: ReturnType<typeof usePlanWrites>; base: string; onEdit: () => void }) {
  const { t, label, formatDate } = useT();
  const toast = useToast();
  const errorText = useErrorText();
  const { readOnly, hint } = useReadOnly(ws);
  const action = usePointAction(ws);
  const [dialog, setDialog] = useState<'import' | 'evidence' | null>(null);
  const current = view.current!;
  const results = view.comparison !== null && view.comparison.runs.length > 0;
  const write = { type: 'button', disabled: readOnly, title: readOnly ? hint : undefined } as const;
  return (
    <>
      <div className="grid gap-3 text-sm print:hidden">
        <p>{t('web.plan.version_line', { version: current.version, date: formatDate(current.locked_at) })}</p>
        {p.experiment_evidence && <Recorded evidence={p.experiment_evidence} view={view} to={`/w/${encodeURIComponent(ws)}/points/${p.id}`} />}
        <div className="flex flex-wrap gap-2">
          {!view.archived && (
            <>
              <button {...write} className="btn btn-primary" onClick={() => setDialog('import')}>{t('web.plan.import')}</button>
              <button {...write} className="btn" disabled={readOnly || EVIDENCE_CLOSED.has(p.status)} title={readOnly ? hint : EVIDENCE_CLOSED.has(p.status) ? t('web.plan.evidence_closed', { status: label(`points.status.${p.status}`) }) : undefined} onClick={() => setDialog('evidence')}>{t('web.plan.evidence')}</button>
              <button {...write} className="btn" onClick={onEdit}>{t(view.draft ? 'web.plan.change_on' : 'web.plan.change')}</button>
            </>
          )}
          <SheetActions ws={ws} pid={p.id} version={current.version} />
        </div>
        {view.draft && view.draft_saved_at && <p className={`rounded-md border px-3 py-2 ${TONE_CLASSES.info}`}>{t('web.plan.has_draft', { time: formatDate(view.draft_saved_at), version: current.version })}</p>}
        {p.status === 'in_progress' && p.stage === 'planning' && !view.archived && (
          <div className="flex flex-wrap items-center gap-2">
            <span>{t('web.plan.stage.text')}</span>
            <button
              {...write}
              className="btn btn-sm"
              disabled={readOnly || action.isPending}
              onClick={() =>
                action.mutate(
                  { point: p, action: 'advance_stage', extra: { stage: 'experimenting' } },
                  {
                    onSuccess: () => toast.push({ kind: 'success', message: t('web.plan.stage.done') }),
                    onError: (error) => toast.push({ kind: 'error', message: errorText(error) }),
                  },
                )
              }
            >
              {t('web.plan.stage.button')}
            </button>
          </div>
        )}
      </div>
      <div className="grid grid-cols-1 gap-5 print:hidden">
        <PlanResults ws={ws} view={view} writes={writes} disabled={readOnly || view.archived} />
      </div>
      <Sheet key={String(results)} open={!results}><PlanSheet ws={ws} pid={p.id} version={current.version} /></Sheet>
      <div className="print:hidden">
        <PlanVersions view={view} base={base} />
      </div>
      {dialog === 'import' && <ImportRunDialog ws={ws} point={p.id} onClose={() => setDialog(null)} />}
      {dialog === 'evidence' && <EvidenceDialog ws={ws} point={p} onClose={() => setDialog(null)} />}
    </>
  );
}

/** The one evidence record of the point: which comparison, how strong, whether it still holds, and what it lacks. */
function Recorded({ evidence: e, view, to }: { evidence: ExperimentEvidence; view: PlanPage; to: string }) {
  const tr = useT();
  const { t } = tr;
  const invalid = [...(e.void_runs?.length ? [t('points.evidence.void', { runs: listed(tr, e.void_runs) })] : []), ...(e.card_changed ? [t('points.evidence.card_changed')] : [])];
  const since = sinceText(tr, view.evidence_since);
  const state = invalid.length ? invalid : since ? [since] : [t('web.plan.evidence_valid'), t(`points.evidence.${evidenceStanding(e)}`)];
  const earlier = e.plan && e.plan.version !== view.current?.version && t('plans.evidence.recorded_under', { version: e.plan.version });
  const tone = invalid.length ? 'text-red-700 dark:text-red-300' : since ? 'text-amber-800 dark:text-amber-200' : '';
  return (
    <p data-testid="plan-evidence">
      {sentences(tr, [t('web.plan.evidence_recorded', { evidence: evidenceLine(tr, e) }), ...(earlier ? [earlier] : [])])} <span className={tone}>{sentences(tr, state)}</span>{' '}
      <Link className="underline" to={to}>{t('web.plan.evidence_open')}</Link>
    </p>
  );
}

/** The document of the page: folded or not, it is what gets printed. */
function Sheet({ open: initially = false, children }: { open?: boolean; children: ReactNode }) {
  const { t } = useT();
  const [open, setOpen] = useState(initially);
  return (
    <section className="card min-w-0 p-4 sm:p-5 print:border-0 print:p-0 print:shadow-none" aria-label={t('web.plan.sheet.title')}>
      <button type="button" className="font-serif text-lg print:hidden" aria-expanded={open} onClick={() => setOpen(!open)}>
        <span aria-hidden="true" className="mr-1.5 inline-block text-sm">{open ? '▼' : '▶'}</span>
        {t('web.plan.sheet.title')}
      </button>
      <div className={open ? '' : 'hidden print:block'}>{children}</div>
    </section>
  );
}

function SheetActions({ ws, pid, version }: { ws: WorkspaceId; pid: string; version: number }) {
  const { t, locale } = useT();
  const client = useClient();
  return (
    <div className="flex flex-wrap gap-2 print:hidden">
      <button type="button" className="btn" onClick={() => window.print()}>{t('web.plan.print')}</button>
      <a className="btn" href={client.planSheetUrl(ws, pid, { version, locale })} download>{t('web.plan.markdown')}</a>
    </div>
  );
}
