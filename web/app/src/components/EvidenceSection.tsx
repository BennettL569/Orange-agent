import { useState } from 'react';
import { Link } from 'react-router';
import { RIGOR_ITEMS, type ExperimentEvidence, type ResearchPoint, type WorkspaceId } from '@orange/sdk';
import { useReadOnly } from '../api/useReadOnly';
import { useT, type Translator } from '../i18n/useT';
import { EvidenceDialog } from './EvidenceDialog';
import { Badge, Section, TONE_CLASSES } from './ui';

/** Statuses in which recording is refused by the server (409 `point.evidence_refused`). */
const CLOSED: ReadonlySet<string> = new Set(['draft', 'archived', 'verifying']);

export function evidenceExplanation({ label }: Pick<Translator, 'label'>, e: ExperimentEvidence): string {
  return label(`points.evidence.reason.${e.reason}`, { method: e.method.seeds.length, baseline: e.baseline.seeds.length });
}

/** E, its explanation, both arms, the runs and notes: shared by the point page and the preview. */
export function EvidenceSummary({ ws, evidence: e }: { ws: WorkspaceId; evidence: ExperimentEvidence }) {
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
        {e.split ? ` · ${e.split}` : ''}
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
          </li>
        ))}
      </ul>
      {e.notes.map((n) => (
        <p key={n} className="muted text-xs">
          {label(`points.evidence.note.${n}`)}
        </p>
      ))}
    </div>
  );
}

export function EvidenceSection({ ws, point: p }: { ws: WorkspaceId; point: ResearchPoint }) {
  const { t, label, roleLabel, formatDate } = useT();
  const { readOnly, hint } = useReadOnly(ws);
  const [open, setOpen] = useState(false);
  const e = p.experiment_evidence;
  const hasVoid = (e?.void_runs?.length ?? 0) > 0;
  const cardChanged = Boolean(e?.card_changed);
  const date = e?.recorded_at ? formatDate(e.recorded_at) : '';
  const actor = e?.recorded_by;
  const actorName = !actor ? '—' : actor.kind === 'user' ? t('common.actor.user') : actor.kind === 'agent' ? t('common.actor.agent', { name: roleLabel(actor.id) }) : t('common.actor.system');
  return (
    <Section
      title={label('points.evidence.title')}
      actions={
        CLOSED.has(p.status) ? undefined : (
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
          <EvidenceSummary ws={ws} evidence={e} />
          <div className="text-sm" data-testid="evidence-statement">
            <p className="label">{t('web.point.evidence_record.statement_title')}</p>
            <p className="muted text-xs">{label('points.evidence.statement', { date })}</p>
            <ul className="mt-1 grid gap-0.5">
              {RIGOR_ITEMS.map((item) => {
                const v = e.rigor[item];
                return (
                  <li key={item} className="flex flex-wrap items-center gap-2">
                    <span>{label(`points.rigor.${item}`)}</span>
                    <Badge tone={v === true ? 'success' : v === false ? 'danger' : 'neutral'}>
                      {t(v === true ? 'web.point.evidence_record.passed' : v === false ? 'web.point.evidence_record.failed' : 'web.point.evidence_record.unanswered')}
                    </Badge>
                    {e.rigor_notes?.[item] && <span className="muted text-xs">{e.rigor_notes[item]}</span>}
                  </li>
                );
              })}
            </ul>
          </div>
          {RIGOR_ITEMS.some((item) => e.rigor[item] !== true) && <p className="muted text-xs">{label('points.evidence.rigor_open')}</p>}
          <p className="muted text-xs">{label('points.evidence.recorded_by', { actor: actorName, date, version: e.rule_version })}</p>
        </div>
      )}
      {open && <EvidenceDialog ws={ws} point={p} onClose={() => setOpen(false)} />}
    </Section>
  );
}
