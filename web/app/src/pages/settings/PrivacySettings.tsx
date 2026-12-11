import { useState } from 'react';
import type { CrashReport, DataFlowEntry, DataFlowModel, DataFlowReport, FlowGroup, FlowStatus, WorkspaceId } from '@orange/sdk';
import { useClearCrashReports, useConfig, useCrashReport, useCrashReports, useDataFlow, usePatchConfig } from '../../api/hooks';
import { useReadOnly } from '../../api/useReadOnly';
import { useToast } from '../../components/Toasts';
import { Badge, Dialog, EmptyState, ErrorState, Loading, Section, useErrorText } from '../../components/ui';
import { useT } from '../../i18n/useT';

type Mode = 'local_models_only' | 'zdr_only';

const GROUP_ORDER: FlowGroup[] = ['models', 'knowledge', 'literature', 'venues', 'components', 'connections', 'compute', 'updates', 'telemetry'];
const STATUS_TONE: Record<FlowStatus, 'warning' | 'neutral' | 'danger'> = { local: 'neutral', active: 'warning', off: 'neutral', refused: 'danger' };

/** Whether a project privacy mode would refuse `m` (the server's rule: `orange_core.models.routing.privacy_violation`). */
function refusedBy(m: DataFlowModel, mode: Mode): boolean {
  return mode === 'local_models_only' ? m.locality === 'remote' : !m.zdr;
}

/**
 * Roles that would stop working when `mode` is turned on: every enabled model of the role would be
 * refused. Computed in the browser from the data-flow report so the user sees it before saving.
 */
export function rolesRefusedBy(report: DataFlowReport | undefined, mode: Mode): string[] {
  if (!report) return [];
  return report.entries
    .filter((e) => e.role && e.models.some((m) => m.enabled))
    .filter((e) => e.models.filter((m) => m.enabled && !m.refused_by).every((m) => refusedBy(m, mode)))
    .map((e) => e.role!);
}

/**
 * Privacy (plan §5.18): the project's privacy modes, the data-flow panel (everything that can contact
 * something outside this computer) and the local crash reports.
 */
export function PrivacySettings({ ws }: { ws: WorkspaceId }) {
  const { t } = useT();
  return (
    <Section id="settings-privacy" title={t('web.settings.privacy.title')}>
      <p className="muted mb-3 text-sm">{t('web.settings.privacy.intro')}</p>
      <PrivacyModes ws={ws} />
      <DataFlowPanel ws={ws} />
      <CrashReports />
    </Section>
  );
}

function PrivacyModes({ ws }: { ws: WorkspaceId }) {
  const { t, roleLabel } = useT();
  const config = useConfig(ws);
  const flow = useDataFlow(ws);
  const patch = usePatchConfig(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [confirm, setConfirm] = useState<{ mode: Mode; roles: string[] } | null>(null);

  if (config.isPending) return <Loading />;
  if (config.isError) return <ErrorState error={config.error} onRetry={() => void config.refetch()} />;
  const privacy = config.data.privacy ?? { local_models_only: false, zdr_only: false };

  const save = (mode: Mode, on: boolean) => {
    if (readOnly) return;
    patch.mutate(
      { privacy: { [mode]: on } },
      {
        onSuccess: () => toast.push({ kind: 'success', message: t('web.settings.saved') }),
        onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
      },
    );
  };
  const toggle = (mode: Mode, on: boolean) => {
    if (readOnly) return;
    if (!on) return save(mode, false);
    const roles = rolesRefusedBy(flow.data, mode);
    if (roles.length) setConfirm({ mode, roles });
    else save(mode, true);
  };

  return (
    <fieldset className="mb-5" data-testid="privacy-modes">
      <legend className="mb-2 font-sans text-sm font-semibold">{t('web.settings.privacy.modes')}</legend>
      {(['local_models_only', 'zdr_only'] as const).map((mode) => (
        <label key={mode} className="mb-2 flex items-start gap-2 text-sm" htmlFor={`privacy-${mode}`}>
          <input
            id={`privacy-${mode}`}
            type="checkbox"
            className="mt-0.5"
            checked={privacy[mode] === true}
            disabled={patch.isPending || readOnly}
            title={readOnly ? hint : undefined}
            onChange={(e) => toggle(mode, e.target.checked)}
          />
          <span>
            {t(`web.settings.privacy.${mode}`)}
            <span className="muted block text-xs">{t(`web.settings.privacy.${mode}_hint`)}</span>
          </span>
        </label>
      ))}
      <Dialog
        open={confirm !== null}
        title={t('web.settings.privacy.confirm_title')}
        onClose={() => setConfirm(null)}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setConfirm(null)}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="btn btn-primary"
              disabled={readOnly}
              title={readOnly ? hint : undefined}
              onClick={() => {
                if (confirm) save(confirm.mode, true);
                setConfirm(null);
              }}
            >
              {t('web.settings.privacy.confirm_on')}
            </button>
          </>
        }
      >
        {confirm && (
          <>
            <p className="mb-2 text-sm">{t('web.settings.privacy.confirm_body', { count: confirm.roles.length })}</p>
            <ul className="mb-2 list-disc pl-5 text-sm" data-testid="privacy-refused-roles">
              {confirm.roles.map((role) => (
                <li key={role}>{roleLabel(role)}</li>
              ))}
            </ul>
            <p className="muted text-xs">{t('web.settings.privacy.confirm_hint')}</p>
          </>
        )}
      </Dialog>
    </fieldset>
  );
}

function featureLabel(entry: DataFlowEntry, label: (id: string, values?: Record<string, string>) => string, roleLabel: (r: string) => string) {
  if (entry.role) return roleLabel(entry.role);
  for (const prefix of ['components.install.', 'compute.ssh.']) {
    if (entry.feature.startsWith(prefix)) return label(`privacy.feature.${prefix.slice(0, -1)}`, { id: entry.feature.slice(prefix.length) });
  }
  return label(`privacy.feature.${entry.feature}`);
}

function DataFlowPanel({ ws }: { ws: WorkspaceId }) {
  const { t, label, roleLabel } = useT();
  const flow = useDataFlow(ws);
  const [showAll, setShowAll] = useState(false);

  if (flow.isPending) return <Loading />;
  if (flow.isError) return <ErrorState error={flow.error} onRetry={() => void flow.refetch()} />;
  const report = flow.data;
  const hidden = report.entries.filter((e) => e.status === 'off' && e.reason === 'not_routed');
  const shown = showAll ? report.entries : report.entries.filter((e) => !hidden.includes(e));
  const groups = GROUP_ORDER.map((g) => [g, shown.filter((e) => e.group === g)] as const).filter(([, rows]) => rows.length);

  return (
    <div className="mt-6 mb-5 border-t border-stone-200/80 pt-4 dark:border-stone-800" data-testid="dataflow">
      <h3 className="mb-1 font-sans text-sm font-semibold">{t('web.settings.privacy.dataflow')}</h3>
      <p className="mb-1 text-sm text-emerald-700 dark:text-emerald-300">{t('web.settings.privacy.telemetry_none')}</p>
      <p className="muted mb-3 text-xs">
        {t('web.settings.privacy.external_search', { mode: label(`privacy.external_search.${report.external_search}`) })}
      </p>
      {groups.map(([group, rows]) => (
        <div key={group} className="orange-scrollbar mb-4 overflow-x-auto last:mb-3">
          <table className="data-table min-w-[700px]">
            <caption className="pb-1 text-left text-sm font-medium">{label(`privacy.group.${group}`)}</caption>
            <thead>
              <tr>
                <th scope="col">{t('web.settings.privacy.col.feature')}</th>
                <th scope="col">{t('web.settings.privacy.col.endpoints')}</th>
                <th scope="col">{t('web.settings.privacy.col.sends')}</th>
                <th scope="col">{t('web.settings.privacy.col.when')}</th>
                <th scope="col">{t('web.settings.privacy.col.status')}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((e) => (
                <tr key={e.feature}>
                  <th scope="row" className="text-sm font-medium">
                    {featureLabel(e, label, roleLabel)}
                    {e.models.length > 0 && (
                      <ul className="muted mt-0.5 text-xs font-normal">
                        {e.models.map((m) => (
                          <li key={`${m.position}-${m.ref}`} className="font-mono">
                            {m.ref}
                            {m.refused_by && <span className="ml-1 text-red-700 dark:text-red-300">({label(`privacy.reason.${m.refused_by}`)})</span>}
                          </li>
                        ))}
                      </ul>
                    )}
                  </th>
                  <td className="font-mono text-xs">{e.endpoints.join(', ') || '—'}</td>
                  <td className="text-xs">
                    {e.sends.map((s) => label(`privacy.sends.${s}`)).join('; ')}
                    {e.contact_email && <span className="muted block">{label('privacy.contact_email')}</span>}
                  </td>
                  <td className="text-xs">{label(`privacy.when.${e.when}`)}</td>
                  <td className="text-xs">
                    <Badge tone={STATUS_TONE[e.status]}>{label(`privacy.status.${e.status}`)}</Badge>
                    {e.reason && <span className="muted mt-0.5 block">{label(`privacy.reason.${e.reason}`)}</span>}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ))}
      {hidden.length > 0 && (
        <button type="button" className="btn btn-sm" aria-pressed={showAll} onClick={() => setShowAll((v) => !v)}>
          {showAll ? t('web.settings.privacy.hide_unrouted') : t('web.settings.privacy.show_unrouted', { count: hidden.length })}
        </button>
      )}
    </div>
  );
}

function CrashReports() {
  const { t, label, formatDate } = useT();
  const list = useCrashReports();
  const clear = useClearCrashReports();
  const toast = useToast();
  const errorText = useErrorText();
  const [viewing, setViewing] = useState<string | null>(null);
  const [confirmClear, setConfirmClear] = useState(false);

  return (
    <div className="mt-6 border-t border-stone-200/80 pt-4 dark:border-stone-800" data-testid="crash-reports">
      <h3 className="mb-1 font-sans text-sm font-semibold">{t('web.settings.privacy.crash.title')}</h3>
      {list.isPending ? (
        <Loading />
      ) : list.isError ? (
        <ErrorState error={list.error} onRetry={() => void list.refetch()} />
      ) : (
        <>
          <p className="muted mb-2 text-xs">
            {list.data.enabled ? t('web.settings.privacy.crash.on', { dir: list.data.directory }) : t('web.settings.privacy.crash.off')}
          </p>
          {list.data.items.length === 0 ? (
            <EmptyState>{t('web.settings.privacy.crash.empty')}</EmptyState>
          ) : (
            <>
              <ul className="mb-2 divide-y divide-stone-200 text-sm dark:divide-stone-800">
                {list.data.items.map((r) => (
                  <li key={r.id} className="flex flex-wrap items-center gap-2 py-1.5">
                    <span className="font-mono text-xs">{r.id}</span>
                    <span>{formatDate(r.created_at, { dateStyle: 'medium', timeStyle: 'short' })}</span>
                    <span className="font-mono text-xs">{r.exception_type}</span>
                    <Badge>{label(`privacy.crash.kind.${r.where.kind}`)}</Badge>
                    <button type="button" className="btn btn-sm ml-auto" onClick={() => setViewing(r.id)}>
                      {t('web.settings.privacy.crash.view')}
                    </button>
                  </li>
                ))}
              </ul>
              <button type="button" className="btn btn-sm" onClick={() => setConfirmClear(true)} disabled={clear.isPending}>
                {t('web.settings.privacy.crash.clear')}
              </button>
            </>
          )}
        </>
      )}
      <CrashReportDialog id={viewing} onClose={() => setViewing(null)} />
      <Dialog
        open={confirmClear}
        title={t('web.settings.privacy.crash.clear')}
        onClose={() => setConfirmClear(false)}
        footer={
          <>
            <button type="button" className="btn" onClick={() => setConfirmClear(false)}>
              {t('common.cancel')}
            </button>
            <button
              type="button"
              className="btn btn-danger"
              onClick={() => {
                setConfirmClear(false);
                clear.mutate(undefined, {
                  onSuccess: (r) => toast.push({ kind: 'success', message: t('web.settings.privacy.crash.cleared', { count: r.removed }) }),
                  onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
                });
              }}
            >
              {t('web.settings.privacy.crash.clear_confirm')}
            </button>
          </>
        }
      >
        <p className="text-sm">{t('web.settings.privacy.crash.clear_body')}</p>
      </Dialog>
    </div>
  );
}

function CrashReportDialog({ id, onClose }: { id: string | null; onClose: () => void }) {
  const { t, label } = useT();
  const report = useCrashReport(id);
  return (
    <Dialog open={id !== null} title={t('web.settings.privacy.crash.report', { id: id ?? '' })} onClose={onClose}>
      {report.isPending ? <Loading /> : report.isError ? <ErrorState error={report.error} /> : <CrashDetail report={report.data} kind={label(`privacy.crash.kind.${report.data.where.kind}`)} />}
    </Dialog>
  );
}

function CrashDetail({ report, kind }: { report: CrashReport; kind: string }) {
  const { t } = useT();
  const where = [kind, report.where.method, report.where.route, report.where.job_kind, report.where.command].filter(Boolean).join(' · ');
  return (
    <div className="text-sm" data-testid="crash-detail">
      <p className="muted mb-2 text-xs">{t('web.settings.privacy.crash.scrubbed')}</p>
      <dl className="mb-2 grid grid-cols-[auto_1fr] gap-x-3 gap-y-1 text-xs">
        <dt className="muted">{t('web.settings.privacy.crash.exception')}</dt>
        <dd className="font-mono">{[report.exception_type, ...report.causes].join(' ← ')}</dd>
        <dt className="muted">{t('web.settings.privacy.crash.where')}</dt>
        <dd>{where}</dd>
        <dt className="muted">{t('web.settings.privacy.crash.version')}</dt>
        <dd className="font-mono">
          Orange {report.orange_version} · Python {report.python_version} · {report.os} {report.machine}
        </dd>
      </dl>
      <ol className="max-h-64 overflow-auto rounded border border-stone-200 p-2 font-mono text-xs dark:border-stone-800">
        {report.frames.map((f, i) => (
          <li key={i}>
            {f.module}.{f.function}:{f.line}
          </li>
        ))}
      </ol>
    </div>
  );
}
