import { useState } from 'react';
import { Link, useParams } from 'react-router';
import { isApiError, type RunDetail, type RunRecord } from '@orange/sdk';
import { useMarkRun, useRun, useRunCurves } from '../api/runsHooks';
import { useReadOnly } from '../api/useReadOnly';
import { CurvesOverlay } from '../components/RunCurves';
import { Badge, EmptyState, ErrorState, Loading, Section, TONE_CLASSES, useErrorText } from '../components/ui';
import { useToast } from '../components/Toasts';
import { useT } from '../i18n/useT';
import { costText, durationParts, durationSeconds, hardwareSummary, seedsLabel } from '../lib/runs';
import { usePageTitle } from '../lib/usePageTitle';
import { formatBytes } from '../lib/bytes';

const PROVENANCE_FIELDS = [
  'git_commit',
  'git_dirty',
  'config_sha256',
  'env_lock_sha256',
  'data_manifest_sha256',
  'seeds',
  'hardware',
  'started_at',
  'ended_at',
  'exit_code',
] as const;

export function RunDetailPage() {
  const { ws = '', rid = '' } = useParams();
  const { t, formatDate, formatNumber } = useT();
  const run = useRun(ws, rid);
  usePageTitle(run.data ? run.data.id : rid, ws);
  const base = `/w/${encodeURIComponent(ws)}`;

  if (run.isPending) return <Loading />;
  if (run.isError) {
    if (isApiError(run.error) && run.error.status === 404) return <EmptyState>{t('web.run.not_found')}</EmptyState>;
    return <ErrorState error={run.error} onRetry={() => void run.refetch()} />;
  }
  const r = run.data;
  const record = r.record ?? null;
  const dur = durationParts(durationSeconds(r.started_at, r.ended_at));

  return (
    <article className="grid grid-cols-1 gap-5">
      <nav aria-label={t('web.common.breadcrumb')} className="text-sm">
        <Link to={`${base}/runs`}>← {t('web.run.breadcrumb')}</Link>
      </nav>
      <RunHeader ws={ws} run={r} />
      <Section title={t('web.run.facts_title')} id="run-facts">
        <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
          <Fact label={t('web.run.facts.folder')}>{record?.source?.original_name || r.folder || t('web.run.facts.unknown')}</Fact>
          <Fact label={t('web.run.facts.started')}>{r.started_at ? formatDate(r.started_at) : t('web.run.facts.unknown')}</Fact>
          <Fact label={t('web.run.facts.ended')}>{r.ended_at ? formatDate(r.ended_at) : t('web.run.facts.unknown')}</Fact>
          <Fact label={t('web.run.facts.duration')}>{dur ? t(`web.runs.duration.${dur.key}`, dur) : t('web.run.facts.unknown')}</Fact>
          <Fact label={t('web.run.facts.exit_code')}>{r.exit_code ?? t('web.run.facts.unknown')}</Fact>
          <Fact label={t('web.run.facts.cost')}>
            {costText(t, (v) => formatNumber(v), record?.cost ?? r.cost, t('web.run.facts.unknown'))}
          </Fact>
          <Fact label={t('web.run.facts.where')}>{r.backend_host ?? r.backend_id ?? t('web.run.facts.unknown')}</Fact>
          <Fact label={t('web.run.facts.seeds')}>{seedsLabel(r.seeds) ?? t('web.run.facts.unknown')}</Fact>
          <Fact label={t('web.run.facts.labels')}>
            {Object.entries(r.labels ?? {}).map(([k, v]) => `${k}=${v}`).join(', ') || t('web.run.facts.unknown')}
          </Fact>
          {record?.notes && <Fact label={t('web.run.facts.notes')}>{record.notes}</Fact>}
          {(record?.command || record?.spec?.argv) && (
            <Fact label={t('web.run.facts.command')}>
              <code className="font-mono text-xs">{(record?.command ?? record?.spec?.argv ?? []).join(' ')}</code>
            </Fact>
          )}
        </dl>
      </Section>
      <Provenance record={record} run={r} />
      <Section title={t('web.run.metrics_title')} id="run-metrics">
        {Object.keys(r.metrics ?? {}).length === 0 ? (
          <EmptyState>{t('web.run.metrics.empty')}</EmptyState>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">{t('web.run.metrics.col.metric')}</th>
                <th scope="col">{t('web.run.metrics.col.value')}</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(r.metrics).map(([k, v]) => (
                <tr key={k}>
                  <td className="font-mono text-xs">{k}</td>
                  <td className="font-mono text-xs">{formatNumber(v, { maximumSignificantDigits: 6 })}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>
      <RunCurvesSection ws={ws} rid={r.id} />
      <Section title={t('web.run.ledger_title')} id="run-ledger">
        {(r.ledger ?? []).length === 0 ? (
          <EmptyState>{t('web.run.ledger.empty')}</EmptyState>
        ) : (
          <div className="orange-scrollbar overflow-x-auto">
            <table className="data-table min-w-[720px]">
              <thead>
                <tr>
                  <th scope="col">{t('web.runs.ledger.col.entry')}</th>
                  <th scope="col">{t('web.runs.ledger.col.metric')}</th>
                  <th scope="col">{t('web.runs.ledger.col.value')}</th>
                  <th scope="col">{t('web.runs.ledger.col.split')}</th>
                  <th scope="col">{t('web.runs.ledger.col.seed')}</th>
                  <th scope="col">{t('web.runs.ledger.col.step')}</th>
                  <th scope="col">{t('web.runs.ledger.col.source')}</th>
                </tr>
              </thead>
              <tbody>
                {r.ledger.map((e) => (
                  <tr key={e.id}>
                    <td className="font-mono text-xs">{e.id}</td>
                    <td className="font-mono text-xs">{e.name}</td>
                    <td className="font-mono text-xs">{formatNumber(e.value, { maximumSignificantDigits: 6 })}</td>
                    <td className="text-xs">{e.split ?? '—'}</td>
                    <td className="font-mono text-xs">{e.seed ?? '—'}</td>
                    <td className="font-mono text-xs">{e.step ?? '—'}</td>
                    <td className="font-mono text-xs">{e.source.file}{e.source.line != null ? `:${e.source.line}` : ''}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </Section>
      <Section title={t('web.run.files_title')} id="run-files">
        {(record?.files ?? []).length === 0 ? (
          <EmptyState>{t('web.run.files.empty')}</EmptyState>
        ) : (
          <table className="data-table">
            <thead>
              <tr>
                <th scope="col">{t('web.run.files.col.path')}</th>
                <th scope="col">{t('web.run.files.col.size')}</th>
              </tr>
            </thead>
            <tbody>
              {(record?.files ?? []).map((f) => (
                <tr key={f.path}>
                  <td className="font-mono text-xs">{f.path}</td>
                  <td className="text-xs">{formatBytes({ formatNumber }, f.bytes)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </Section>
    </article>
  );
}

function Fact({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="label">{label}</dt>
      <dd className="m-0">{children}</dd>
    </div>
  );
}

function RunHeader({ ws, run }: { ws: string; run: RunDetail }) {
  const { t, label } = useT();
  const mark = useMarkRun(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [voidReason, setVoidReason] = useState<string | null>(null);
  const [voidError, setVoidError] = useState<string | null>(null);
  const base = `/w/${encodeURIComponent(ws)}`;
  const act = (m: 'for_paper' | 'none') => {
    if (readOnly) return;
    mark.mutate(
      { rid: run.id, body: { mark: m, revision: run.revision } },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t(m === 'for_paper' ? 'web.runs.marked_toast' : 'web.runs.unmarked_toast', { id: run.id }) }),
        onError: (err) => {
          if (isApiError(err) && err.status === 409 && err.code === 'conflict') toast.push({ kind: 'error', message: t('web.runs.conflict') });
          else toast.push({ kind: 'error', message: errorText(err) });
        },
      },
    );
  };
  // voiding keeps the typed reason on error; the box closes only on success
  const confirmVoid = () => {
    if (readOnly || !voidReason?.trim()) return;
    setVoidError(null);
    mark.mutate(
      { rid: run.id, body: { mark: 'void', reason: voidReason.trim(), revision: run.revision } },
      {
        onSuccess: () => {
          toast.push({ kind: 'success', message: t('web.runs.voided_toast', { id: run.id }) });
          setVoidReason(null);
        },
        onError: (err) => {
          setVoidError(isApiError(err) && err.status === 409 && err.code === 'conflict' ? t('web.runs.conflict') : errorText(err));
        },
      },
    );
  };
  return (
    <header className="grid gap-2">
      <div className="flex flex-wrap items-center gap-2 text-sm">
        <span className="font-mono text-lg font-semibold">{run.id}</span>
        <Badge tone={run.status === 'succeeded' ? 'success' : run.status === 'failed' ? 'danger' : 'neutral'}>{label(`compute.run_status.${run.status}`)}</Badge>
        {run.mark === 'for_paper' && <Badge tone="accent">{label('compute.mark.for_paper')}</Badge>}
        {run.mark === 'void' && <Badge tone="danger" title={run.mark_reason ?? undefined}>{label('compute.mark.void')}</Badge>}
        <Badge tone={run.provenance === 'complete' ? 'success' : 'warning'} title={run.provenance === 'partial' ? run.missing_provenance.map((f) => label(`compute.provenance.field.${f}`)).join(', ') : undefined}>
          {label(`compute.provenance.${run.provenance}`)}
          {run.provenance === 'partial' && run.missing_provenance.length > 0 && (
            <span className="sr-only">: {run.missing_provenance.map((f) => label(`compute.provenance.field.${f}`)).join(', ')}</span>
          )}
        </Badge>
        <Link to={`${base}/runs?experiment=${encodeURIComponent(run.experiment_id)}`} className="font-mono text-xs">{run.experiment_id}</Link>
        {run.point_id && <Link to={`${base}/points/${encodeURIComponent(run.point_id)}`} className="font-mono text-xs">{run.point_id}</Link>}
      </div>
      {run.mark === 'void' && run.mark_reason && <p className="muted text-xs">{t('web.runs.void_reason_title', { reason: run.mark_reason })}</p>}
      <div className="flex flex-wrap gap-2">
        {run.mark !== 'for_paper' && run.mark !== 'void' && (
          <button type="button" className="btn btn-sm" disabled={mark.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => act('for_paper')}>{t('web.runs.action.mark_for_paper')}</button>
        )}
        {run.mark === 'for_paper' && (
          <button type="button" className="btn btn-sm" disabled={mark.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => act('none')}>{t('web.runs.action.remove_mark')}</button>
        )}
        {run.mark !== 'void' && (
          <button type="button" className="btn btn-sm btn-ghost" disabled={mark.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => setVoidReason('')}>{t('web.runs.action.void')}</button>
        )}
      </div>
      {voidReason !== null && (
        <div className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`}>
          <p className="mb-2">{t('web.runs.void.body')}</p>
          <textarea className="input" value={voidReason} onChange={(e) => setVoidReason(e.target.value)} rows={2} maxLength={2000} aria-label={t('web.runs.void.reason')} />
          {voidError && <p role="alert" className="mt-2 text-xs text-red-700 dark:text-red-300">{voidError}</p>}
          <div className="mt-2 flex gap-2">
            <button type="button" className="btn btn-sm btn-danger" disabled={!voidReason.trim() || mark.isPending || readOnly} title={readOnly ? hint : undefined} onClick={confirmVoid}>
              {t('web.runs.void.confirm')}
            </button>
            <button type="button" className="btn btn-sm" onClick={() => { setVoidReason(null); setVoidError(null); }}>{t('common.cancel')}</button>
          </div>
        </div>
      )}
    </header>
  );
}

function CopyValue({ field, value }: { field: string; value: string }) {
  const { t } = useT();
  const toast = useToast();
  const short = value.length > 12 ? `${value.slice(0, 12)}…` : value;
  return (
    <span className="inline-flex items-center gap-1">
      <code className="font-mono text-xs" title={value}>{short}</code>
      <button
        type="button"
        className="btn btn-sm btn-ghost"
        aria-label={t('web.run.provenance.copy_aria', { field })}
        onClick={() => {
          void navigator.clipboard?.writeText(value);
          toast.push({ kind: 'success', message: t('web.run.provenance.copied', { field }) });
        }}
      >
        ⧉
      </button>
    </span>
  );
}

function Provenance({ record, run }: { record: RunRecord | null; run: RunDetail }) {
  const { t, label, formatDate } = useT();
  const p = record?.provenance ?? {};
  const missing = new Set(run.missing_provenance ?? []);
  const valueOf = (field: string): string | null => {
    switch (field) {
      case 'git_dirty':
        return p.git_dirty == null
          ? null
          : p.git_dirty
            ? `${t('web.run.provenance.git_dirty_yes')}${p.git_dirty_sha256 ? ` (${p.git_dirty_sha256})` : ''}`
            : t('web.run.provenance.git_dirty_no');
      case 'seeds':
        return p.seeds ? Object.entries(p.seeds).map(([k, v]) => `${k}=${v}`).join(' ') : null;
      case 'hardware':
        return hardwareSummary(t, p.hardware) || null;
      case 'started_at':
        return record?.started_at ? formatDate(record.started_at) : null;
      case 'ended_at':
        return record?.ended_at ? formatDate(record.ended_at) : null;
      case 'exit_code':
        return record?.exit_code != null ? String(record.exit_code) : null;
      default:
        return (p as Record<string, unknown>)[field] as string | null;
    }
  };
  return (
    <Section title={t('web.run.provenance_title')} id="run-provenance">
      <dl className="grid grid-cols-1 gap-x-6 gap-y-2 text-sm sm:grid-cols-2">
        {[...(p.contract_sha256 ? ['contract_sha256'] : []), ...PROVENANCE_FIELDS].map((field) => {
          const value = valueOf(field);
          const isMissing = missing.has(field) || value == null;
          const fieldName = label(`compute.provenance.field.${field}`);
          return (
            <div key={field} className="flex flex-col gap-0.5" data-testid={`prov-${field}`}>
              <dt className="label">{fieldName}</dt>
              <dd className="m-0">
                {isMissing ? (
                  <span className="muted text-xs">{t('web.run.provenance.missing')}</span>
                ) : field === 'hardware' || field === 'seeds' || field === 'git_dirty' || field === 'started_at' || field === 'ended_at' || field === 'exit_code' ? (
                  <span className="text-xs">{value}</span>
                ) : (
                  <CopyValue field={fieldName} value={String(value)} />
                )}
              </dd>
            </div>
          );
        })}
      </dl>
      {run.data_manifest && (
        <p className="muted mt-3 text-xs">
          {t('web.run.provenance.data_manifest')}: {label([`data.manifest_status.${run.data_manifest.status}`, run.data_manifest.status])}
        </p>
      )}
    </Section>
  );
}

function RunCurvesSection({ ws, rid }: { ws: string; rid: string }) {
  const { t } = useT();
  const curves = useRunCurves(ws, rid);
  return (
    <Section title={t('web.run.curves_title')} id="run-curves">
      {curves.isPending ? (
        <Loading />
      ) : curves.isError ? (
        <ErrorState error={curves.error} onRetry={() => void curves.refetch()} />
      ) : (
        <CurvesOverlay entries={[{ runId: rid, curves: curves.data }]} />
      )}
    </Section>
  );
}
