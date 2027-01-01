import { useState } from 'react';
import { Link } from 'react-router';
import { RIGOR_ITEMS, type ExperimentEvidence, type ResearchPoint, type WorkspaceId } from '@orange/sdk';
import { usePlan } from '../api/planHooks';
import { useReadOnly } from '../api/useReadOnly';
import { useT, type Translator } from '../i18n/useT';
import { answerText, evidenceStanding, OPEN_ON_PLAN, ownValueText, planLines, sinceText, splitText } from '../lib/plan';
import { EvidenceDialog } from './EvidenceDialog';
import { Badge, Section, TONE_CLASSES } from './ui';

/** Statuses in which recording is refused by the server (409 `point.evidence_refused`). */
export const EVIDENCE_CLOSED: ReadonlySet<string> = new Set(['draft', 'archived', 'verifying']);

export function evidenceExplanation({ label }: Pick<Translator, 'label'>, e: ExperimentEvidence): string {
  return label(`points.evidence.reason.${e.reason}`, { method: e.method.seeds.length, baseline: e.baseline.seeds.length });
}

/** E, its explanation, both arms, the runs and notes: shared by the point page and the preview. */
export function EvidenceSummary({ ws, pid, evidence: e }: { ws: WorkspaceId; pid: string; evidence: ExperimentEvidence }) {
  const tr = useT();
  const { t, label, formatNumber } = tr;
  const stat = (v: number | null) => (v === null ? '—' : formatNumber(v, { maximumSignificantDigits: 4 }));
  return (
    <div className="grid gap-2 text-sm" data-testid="evidence-summary">
      <p>
        <strong>{t('web.point.evidence_record.score', { score: e.e_score })}</strong> {evidenceExplanation(tr, e)}
      </p>
      <p className="muted text-xs">
        <span className="font-mono">{e.metric}</span> · {label(`points.evidence.better.${e.better}`)}
        {e.split ? ` · ${splitText(tr, e)}` : ''}
        {e.unit ? ` · ${e.unit}` : ''}
        {e.p_value !== null ? ` · ${t('web.point.evidence_record.p_value', { p: stat(e.p_value) })}` : ''}
      </p>
      <ul className="text-xs">
        {(['method', 'baseline'] as const).map((arm) => (
          <li key={arm}>{t('web.point.evidence_record.arm', { arm: label(`points.evidence.arm.${arm}`), seeds: e[arm].seeds.join(', ') || '—', mean: stat(e[arm].mean), std: stat(e[arm].std) })}</li>
        ))}
      </ul>
      <ul className="grid gap-0.5 text-xs">
        {e.runs.map((r) => (
          <li key={`${r.arm}-${r.run_id}`}>
            {label(`points.evidence.arm.${r.arm}`)}:{' '}
            <Link className="link font-mono" to={`/w/${ws}/runs/${r.run_id}`}>
              {r.run_id}
            </Link>
            {!r.used && <span className="muted"> — {label(`points.evidence.run_reason.${r.reason}`)}</span>}
            {r.metric && <span className="muted">{t('points.evidence.other_name', { value: ownValueText(tr, e, r) })}</span>}
          </li>
        ))}
      </ul>
      {e.notes.map((n) => (
        <p key={n} className="muted text-xs">
          {label(`points.evidence.note.${n}`)}
        </p>
      ))}
      {e.plan && <FromPlan ws={ws} pid={pid} evidence={e} />}
    </div>
  );
}

/** What the experiment plan said about the evidence at the recording. */
function FromPlan({ ws, pid, evidence: e }: { ws: WorkspaceId; pid: string; evidence: ExperimentEvidence }) {
  const tr = useT();
  const { t, label } = tr;
  const answers = RIGOR_ITEMS.flatMap((item) => (e.plan?.answers[item] ? [{ item, ...e.plan.answers[item] }] : []));
  return (
    <div className="text-sm" data-testid="evidence-plan">
      <p className="label">{t('plans.evidence.title')}</p>
      <dl className="grid gap-1">
        {answers.map((a) => (
          <div key={a.item}>
            <dt className="font-medium">{label(`points.rigor.${a.item}`)}</dt>
            <dd>{answerText(tr, e, a.item)}</dd>
          </div>
        ))}
      </dl>
      <ul className="muted mt-1 grid gap-0.5 text-xs">
        {planLines(tr, e).map((line) => (
          <li key={line}>{line}</li>
        ))}
      </ul>
      {answers.some((a) => OPEN_ON_PLAN.includes(a.reason)) && (
        <p className="mt-1 text-xs">
          <Link to={`/w/${encodeURIComponent(ws)}/points/${pid}/plan#values`}>{t('web.point.evidence_record.open_plan')}</Link>
        </p>
      )}
    </div>
  );
}

export function EvidenceSection({ ws, point: p }: { ws: WorkspaceId; point: ResearchPoint }) {
  const tr = useT();
  const { t, label, roleLabel, formatDate } = tr;
  const { readOnly, hint } = useReadOnly(ws);
  const [open, setOpen] = useState(false);
  const e = p.experiment_evidence;
  const hasVoid = (e?.void_runs?.length ?? 0) > 0;
  const cardChanged = Boolean(e?.card_changed);
  // where somebody works on the point and nothing is locked yet
  const atWork = e != null || ['selected', 'in_progress', 'completed'].includes(p.status);
  const plan = usePlan(ws, p.id, atWork).data;
  const since = e ? sinceText(tr, plan?.evidence_since) : '';
  const date = e?.recorded_at ? formatDate(e.recorded_at) : '';
  const actor = e?.recorded_by;
  const actorName = !actor ? '—' : actor.kind === 'user' ? t('common.actor.user') : actor.kind === 'agent' ? t('common.actor.agent', { name: roleLabel(actor.id) }) : t('common.actor.system');
  return (
    <Section
      title={label('points.evidence.title')}
      actions={
        EVIDENCE_CLOSED.has(p.status) ? undefined : (
          <button type="button" className="btn btn-sm" onClick={() => setOpen(true)} disabled={readOnly} title={readOnly ? hint : undefined} data-testid="record-evidence">
            {t('web.point.evidence_record.button')}
          </button>
        )
      }
    >
      {!e ? (
        <p className="muted text-sm">{label('points.evidence.none')}</p>
      ) : (
        <div className="grid gap-3">
          {(hasVoid || cardChanged) && (
            <div role="alert" className={`grid gap-1 rounded border px-3 py-1.5 text-sm ${TONE_CLASSES.danger}`}>
              {hasVoid && <p>{label('points.evidence.void', { runs: e.void_runs!.join(', ') })}</p>}
              {cardChanged && <p>{label('points.evidence.card_changed')}</p>}
            </div>
          )}
          {since && (
            <p role="alert" className={`rounded border px-3 py-1.5 text-sm ${TONE_CLASSES.warning}`} data-testid="evidence-since">
              {since} <Link className="underline" to={`/w/${encodeURIComponent(ws)}/points/${p.id}/plan`}>{t('web.point.evidence_record.open_plan')}</Link>
            </p>
          )}
          <EvidenceSummary ws={ws} pid={p.id} evidence={e} />
          <div className="text-sm" data-testid="evidence-statement">
            <p className="label">{e.plan ? label('points.view.heading.rigor') : t('web.point.evidence_record.statement_title')}</p>
            <p className="muted text-xs">{label(`points.evidence.statement${e.plan ? '_plan' : ''}`, { date })}</p>
            <ul className="mt-1 grid gap-0.5">
              {RIGOR_ITEMS.map((item) => {
                const v = e.rigor[item];
                const state = t(v === true ? 'web.point.evidence_record.passed' : v === false ? 'web.point.evidence_record.failed' : 'web.point.evidence_record.unanswered');
                const source = e.plan?.answers[item]?.source === 'plan' ? 'plan' : 'user';
                return (
                  <li key={item} className="flex flex-wrap items-center gap-2">
                    <span>{label(`points.rigor.${item}`)}</span>
                    <Badge tone={v === true ? 'success' : v === false ? 'danger' : 'neutral'}>
                      {e.plan && typeof v === 'boolean' ? t('plans.evidence.state', { state, source: t(`plans.evidence.by_${source}`) }) : state}
                    </Badge>
                    {e.rigor_notes?.[item] && <span className="muted text-xs">{e.rigor_notes[item]}</span>}
                  </li>
                );
              })}
            </ul>
          </div>
          {evidenceStanding(e) !== 'enough' && <p className="muted text-xs">{label(`points.evidence.${evidenceStanding(e)}`)}</p>}
          <p className="muted text-xs">{label('points.evidence.recorded_by', { actor: actorName, date, version: e.rule_version })}</p>
        </div>
      )}
      {atWork && plan && !plan.current && !plan.archived && !readOnly && (
        <p className="muted mt-3 text-xs">
          {t('web.point.evidence_record.no_plan')} <Link to={`/w/${encodeURIComponent(ws)}/points/${p.id}/plan`}>{t('web.plan.status.write_link')}</Link>
        </p>
      )}
      {open && <EvidenceDialog ws={ws} point={p} onClose={() => setOpen(false)} />}
    </Section>
  );
}
