import { useState } from 'react';
import { Link } from 'react-router';
import { useQueryClient } from '@tanstack/react-query';
import { ApiError, isApiError, type PaperDetail, type PaperValue, type PaperValuesView, type WorkspaceId } from '@orange/sdk';
import { useMarkRun, usePaperValues, useRun, useWritePaperValues } from '../api/runsHooks';
import { qk } from '../api/keys';
import { useReadOnly } from '../api/useReadOnly';
import { useClient } from '../services';
import { useT } from '../i18n/useT';
import { hardwareSummary, seedsLabel } from '../lib/runs';
import { useToast } from './Toasts';
import { Badge, Dialog, EmptyState, ErrorState, Loading, Section, TONE_CLASSES, useErrorText } from './ui';

const OV_RE = /\\(ovn|ov)\{([A-Za-z0-9.-]+)\}/g;

/** The source of one value: the ledger entry and the run's provenance (shared by the panel and the
 * click-through dialog from a section's `\ov{key}`). */
export function ValueSource({ ws, value }: { ws: WorkspaceId; value: PaperValue }) {
  const { t, label, formatDate } = useT();
  const run = useRun(ws, value.run);
  const base = `/w/${encodeURIComponent(ws)}`;
  const r = run.data;
  const p = r?.record?.provenance ?? {};
  const hash = (v: string | null | undefined) => (v ? <code className="font-mono text-xs" title={v}>{v.slice(0, 12)}…</code> : <span className="muted">{t('web.paper.values.source.missing')}</span>);
  return (
    <div className="grid gap-3 text-sm" data-testid={`value-source-${value.key}`}>
      <dl className="grid grid-cols-1 gap-x-6 gap-y-1.5 sm:grid-cols-2">
        <KV k={t('web.paper.values.source.entry')}><code className="font-mono text-xs">{value.entry}</code></KV>
        <KV k={t('web.paper.values.source.raw')}><span className="font-mono text-xs">{value.value}</span></KV>
        <KV k={t('web.paper.values.source.unit')}>{value.ledger_unit ?? '—'}</KV>
        <KV k={t('web.paper.values.source.step')}>{value.step ?? '—'}</KV>
        <KV k={t('web.paper.values.source.file')}><code className="font-mono text-xs">{value.source.file}</code></KV>
        <KV k={t('web.paper.values.source.line')}>{value.source.line ?? '—'}</KV>
      </dl>
      {run.isPending ? (
        <Loading />
      ) : run.isError ? (
        <ErrorState error={run.error} onRetry={() => void run.refetch()} />
      ) : r ? (
        <div className="rounded-md border border-stone-200 p-3 dark:border-stone-700">
          <p className="label mb-2">{t('web.paper.values.source.provenance')}</p>
          <dl className="grid grid-cols-1 gap-x-6 gap-y-1.5 text-xs sm:grid-cols-2">
            <KV k={t('web.paper.values.source.status')}><Badge tone={r.status === 'succeeded' ? 'success' : r.status === 'failed' ? 'danger' : 'neutral'}>{label(`compute.run_status.${r.status}`)}</Badge></KV>
            <KV k={t('web.paper.values.source.mark')}>{r.mark === 'for_paper' ? <Badge tone="accent">{label('compute.mark.for_paper')}</Badge> : r.mark === 'void' ? <Badge tone="danger">{label('compute.mark.void')}</Badge> : <span className="muted">—</span>}</KV>
            <KV k={t('web.run.col.provenance')}>
              <Badge tone={r.provenance === 'complete' ? 'success' : 'warning'} title={r.missing_provenance.map((f) => label(`compute.provenance.field.${f}`)).join(', ')}>
                {label(`compute.provenance.${r.provenance}`)}
                {r.provenance === 'partial' && r.missing_provenance.length > 0 && (
                  <span className="sr-only">: {r.missing_provenance.map((f) => label(`compute.provenance.field.${f}`)).join(', ')}</span>
                )}
              </Badge>
            </KV>
            <KV k={label('compute.provenance.field.git_commit')}>
              {p.git_commit ? <code className="font-mono" title={p.git_commit}>{p.git_commit.slice(0, 12)}…{p.git_dirty ? ` ${t('web.paper.values.source.dirty')}` : ''}</code> : <span className="muted">{t('web.paper.values.source.missing')}</span>}
            </KV>
            <KV k={label('compute.provenance.field.config_sha256')}>{hash(p.config_sha256)}</KV>
            <KV k={label('compute.provenance.field.env_lock_sha256')}>{hash(p.env_lock_sha256)}</KV>
            {p.contract_sha256 && <KV k={label('compute.provenance.field.contract_sha256')}>{hash(p.contract_sha256)}</KV>}
            <KV k={t('web.paper.values.source.data_manifest')}>
              {r.data_manifest ? label([`data.manifest_status.${r.data_manifest.status}`, r.data_manifest.status]) : '—'}
            </KV>
            <KV k={t('web.paper.values.source.seeds')}>{seedsLabel(r.seeds) ?? '—'}</KV>
            <KV k={t('web.paper.values.source.hardware')}>{hardwareSummary(t, p.hardware) || '—'}</KV>
            <KV k={t('web.paper.values.source.where')}>{r.backend_host ?? r.backend_id ?? '—'}</KV>
            <KV k={t('web.paper.values.source.started')}>{r.started_at ? formatDate(r.started_at) : '—'}</KV>
            <KV k={t('web.paper.values.source.ended')}>{r.ended_at ? formatDate(r.ended_at) : '—'}</KV>
          </dl>
          <Link className="mt-2 inline-block text-xs" to={`${base}/runs/${encodeURIComponent(r.id)}`}>{t('web.paper.values.source.run_link', { run: r.id })}</Link>
        </div>
      ) : null}
    </div>
  );
}

function KV({ k, children }: { k: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-col gap-0.5">
      <dt className="label">{k}</dt>
      <dd className="m-0">{children}</dd>
    </div>
  );
}

/** The dialog opened by clicking a `\ov{key}` in a section (or a value's Source button). */
export function ValueSourceDialog({ ws, value, onClose }: { ws: WorkspaceId; value: PaperValue; onClose: () => void }) {
  const { t } = useT();
  return (
    <Dialog open onClose={onClose} title={t('web.paper.values.source_title', { key: value.key })} footer={<button type="button" className="btn" onClick={onClose}>{t('common.close')}</button>}>
      <ValueSource ws={ws} value={value} />
    </Dialog>
  );
}

/** Renders LaTeX text with every `\ov{key}` / `\ovn{key}` as an inline button (React text nodes only,
 * never HTML); clicking opens the value's source. While the values are loading or failed, the button
 * says the values are unavailable; only a loaded key that is neither a value nor excluded says the
 * build stops at it. Each button also carries a visually hidden description of the printed value. */
export function LatexWithValues({ ws, text, values, error }: { ws: WorkspaceId; text: string; values: PaperValuesView | undefined; error?: unknown }) {
  const { t } = useT();
  const errorText = useErrorText();
  const [openKey, setOpenKey] = useState<string | null>(null);
  const loaded = values !== undefined;
  const byKey = new Map((values?.values ?? []).map((v) => [v.key, v]));
  const excluded = new Map((values?.excluded ?? []).map((e) => [e.run, e.reason]));
  const parts: React.ReactNode[] = [];
  let last = 0;
  let m: RegExpExecArray | null;
  OV_RE.lastIndex = 0;
  let i = 0;
  while ((m = OV_RE.exec(text)) !== null) {
    if (m.index > last) parts.push(text.slice(last, m.index));
    const key = m[2]!;
    const value = byKey.get(key);
    const reason = excluded.get(key.split('.')[0]!);
    const description = value ? `${value.text} · ${value.run}` : null;
    const title = description ?? (loaded ? (reason ? t(`web.paper.values.reason.${reason}`) : t('web.paper.values.unknown_key_hint')) : key);
    parts.push(
      <button
        key={`${key}-${i++}`}
        type="button"
        className="rounded bg-accent-50 px-0.5 font-mono text-accent-700 underline decoration-dotted dark:bg-stone-800 dark:text-accent-200"
        title={title}
        onClick={() => setOpenKey(key)}
        data-testid={`ov-${key}`}
      >
        {m[0]}
        {description && <span className="sr-only"> — {description}</span>}
      </button>,
    );
    last = m.index + m[0].length;
  }
  if (last < text.length) parts.push(text.slice(last));
  const openValue = openKey ? byKey.get(openKey) : undefined;
  const openReason = openKey ? excluded.get(openKey.split('.')[0]!) : undefined;
  return (
    <>
      {parts}
      {openKey && openValue && <ValueSourceDialog ws={ws} value={openValue} onClose={() => setOpenKey(null)} />}
      {openKey && !openValue && (
        <Dialog open onClose={() => setOpenKey(null)} title={openKey} footer={<button type="button" className="btn" onClick={() => setOpenKey(null)}>{t('common.close')}</button>}>
          {!loaded ? (
            <p className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="ov-unavailable">
              {t('web.paper.values.unavailable')}
              {error ? ` ${errorText(error)}` : ''}
            </p>
          ) : (
            <p className={`rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.warning}`} data-testid="ov-build-stop">
              {openReason ? t(`web.paper.values.reason.${openReason}`) : t('web.paper.values.unknown_key_hint')}
            </p>
          )}
        </Dialog>
      )}
    </>
  );
}

/** "Numbers from the ledger": the paper's values with click-through to their source, excluded runs,
 * unknown keys, and the write button. Read-only (the GET); the POST regenerates the files. */
export function ValuesPanel({ ws, paper }: { ws: WorkspaceId; paper: PaperDetail }) {
  const { t } = useT();
  const values = usePaperValues(ws, paper.id);
  const write = useWritePaperValues(ws, paper.id);
  const mark = useMarkRun(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const qc = useQueryClient();
  const client = useClient();
  const [openKey, setOpenKey] = useState<string | null>(null);
  const base = `/w/${encodeURIComponent(ws)}`;

  // fetch the run first (through the query cache) so the mark sends the current revision
  const markForPaper = async (runId: string) => {
    if (readOnly) return;
    let revision: number | undefined;
    try {
      const run = await qc.fetchQuery({ queryKey: qk.run(ws, runId), queryFn: () => client.getRun(ws, runId) });
      revision = run.revision;
    } catch (err) {
      toast.push({ kind: 'error', message: errorText(err) });
      return;
    }
    mark.mutate(
      { rid: runId, body: { mark: 'for_paper', revision } },
      {
        onSuccess: () => {
          toast.push({ kind: 'success', message: t('web.paper.values.marked_toast', { run: runId }) });
          void values.refetch();
        },
        onError: (err) => {
          if (isApiError(err) && err.status === 409 && err.code === 'conflict') {
            toast.push({ kind: 'error', message: t('web.runs.conflict') });
            void values.refetch();
          } else {
            toast.push({ kind: 'error', message: errorText(err) });
          }
        },
      },
    );
  };

  const v = values.data;
  const usedSet = new Set(v?.keys_used ?? []);
  const openValue = v?.values.find((x) => x.key === openKey);

  return (
    <Section
      title={t('web.paper.values.title')}
      id="paper-values"
      actions={
        <button type="button" className="btn btn-sm" disabled={write.isPending || readOnly || !v || v.values.length === 0} title={readOnly ? hint : undefined} onClick={() => write.mutate(undefined, { onSuccess: () => toast.push({ kind: 'success', message: t('web.paper.values.write_done') }), onError: (err) => toast.push({ kind: 'error', message: errorText(err) }) })} aria-busy={write.isPending}>
          {t('web.paper.values.write')}
        </button>
      }
    >
      <p className="mb-3 text-xs leading-relaxed">{t('web.paper.values.intro')}</p>
      {values.isPending ? (
        <Loading />
      ) : values.isError ? (
        <ErrorState error={values.error} onRetry={() => void values.refetch()} />
      ) : !v || v.values.length === 0 ? (
        <EmptyState>{t('web.paper.values.empty')}</EmptyState>
      ) : (
        <div className="orange-scrollbar overflow-x-auto">
          <table className="data-table data-table-compact">
            <thead>
              <tr>
                <th scope="col">{t('web.paper.values.col.key')}</th>
                <th scope="col" className="whitespace-nowrap">{t('web.paper.values.col.printed')}</th>
                <th scope="col">{t('web.paper.values.col.metric')}</th>
                <th scope="col" className="whitespace-nowrap">{t('web.paper.values.col.run')}</th>
                <th scope="col" className="whitespace-nowrap">{t('web.paper.values.col.experiment')}</th>
                <th scope="col">{t('web.paper.values.col.used')}</th>
                <th scope="col" className="whitespace-nowrap">{t('web.paper.values.col.source')}</th>
              </tr>
            </thead>
            <tbody>
              {v.values.map((val) => (
                <tr key={val.key} data-testid={`value-row-${val.key}`} className="cursor-pointer" onClick={() => setOpenKey(val.key)}>
                  <td className="font-mono text-xs break-all">
                    {val.key}
                    <button
                      type="button"
                      className="btn btn-sm btn-ghost ml-1"
                      aria-label={t('web.paper.values.copy_aria', { key: val.key })}
                      onClick={(e) => {
                        e.stopPropagation();
                        void navigator.clipboard?.writeText(`\\ov{${val.key}}`);
                        toast.push({ kind: 'success', message: t('web.paper.values.copied', { key: val.key }) });
                      }}
                    >
                      ⧉
                    </button>
                  </td>
                  <td className="font-mono text-xs whitespace-nowrap">{val.text}</td>
                  <td className="text-xs">{val.name}{val.split ? ` · ${val.split}` : ''}{val.seed != null ? ` · ${val.seed}` : ''}</td>
                  <td className="font-mono text-xs whitespace-nowrap"><Link to={`${base}/runs/${encodeURIComponent(val.run)}`} onClick={(e) => e.stopPropagation()}>{val.run}</Link></td>
                  <td className="font-mono text-xs whitespace-nowrap">{val.experiment}</td>
                  <td className="text-xs whitespace-nowrap">
                    {v.keys_used === null ? '—' : usedSet.has(val.key) ? <Badge tone="success">{t('web.paper.values.used.yes')}</Badge> : <span className="muted">{t('web.paper.values.used.no')}</span>}
                  </td>
                  <td className="whitespace-nowrap">
                    <button type="button" className="btn btn-sm" onClick={(e) => { e.stopPropagation(); setOpenKey(val.key); }}>
                      {t('web.paper.values.source_button')}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {v?.keys_used === null && v.keys_error && (
        <p className={`mt-3 rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.warning}`}>
          {t('web.paper.values.keys_error_hint')} {errorText(new ApiError(422, v.keys_error.code, v.keys_error.message ?? '', v.keys_error.details ?? {}))}
        </p>
      )}
      {v && v.unknown_keys && v.unknown_keys.length > 0 && (
        <div className={`mt-3 rounded-md border px-3 py-2 text-xs ${TONE_CLASSES.danger}`} data-testid="values-unknown">
          <p className="font-medium">{t('web.paper.values.unknown_title')}</p>
          <p>{t('web.paper.values.unknown_hint')}</p>
          <p className="mt-1 font-mono">{v.unknown_keys.join(', ')}</p>
        </div>
      )}
      {v && v.excluded.length > 0 && (
        <div className="mt-3" data-testid="values-excluded">
          <p className="label">{t('web.paper.values.excluded_title')}</p>
          <p className="muted text-xs">{t('web.paper.values.excluded_hint')}</p>
          <ul className="mt-1 grid gap-1 text-xs">
            {v.excluded.map((e) => (
              <li key={e.run} className="flex flex-wrap items-center gap-2">
                <span className="font-mono">{e.run}</span>
                <span className="muted">{t(`web.paper.values.reason.${e.reason}`)}</span>
                {e.reason === 'not_marked' && (
                  <button type="button" className="btn btn-sm" disabled={mark.isPending || readOnly} title={readOnly ? hint : undefined} onClick={() => markForPaper(e.run)}>
                    {t('web.paper.values.mark_for_paper')}
                  </button>
                )}
              </li>
            ))}
          </ul>
        </div>
      )}
      {v && v.unused_formats.length > 0 && (
        <p className="muted mt-3 text-xs">{t('web.paper.values.unused_formats', { keys: v.unused_formats.join(', ') })}</p>
      )}
      {openValue && <ValueSourceDialog ws={ws} value={openValue} onClose={() => setOpenKey(null)} />}
    </Section>
  );
}
