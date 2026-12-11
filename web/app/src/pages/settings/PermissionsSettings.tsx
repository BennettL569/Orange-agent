import { useId, useState, type FormEvent } from 'react';
import {
  PERMISSION_MODES,
  type ApprovalsReviewer,
  type PermissionAction,
  type PermissionMode,
  type PermissionRule,
  type PermissionsReport,
  type WorkspaceId,
} from '@orange/sdk';
import { usePatchAppConfig, usePatchConfig, usePermissions } from '../../api/hooks';
import { useReadOnly } from '../../api/useReadOnly';
import { useToast } from '../../components/Toasts';
import { Badge, ErrorState, Field, Loading, Section, TONE_CLASSES, useErrorText } from '../../components/ui';
import { useT } from '../../i18n/useT';

type Scope = 'project' | 'app';
const ACTIONS: PermissionAction[] = ['allow', 'ask', 'deny'];
const DECISION_TONE: Record<PermissionAction, 'success' | 'warning' | 'danger'> = { allow: 'success', ask: 'warning', deny: 'danger' };

/** The settings stored at `scope` (the project's may leave mode / reviewer empty = the app's). */
function settingsAt(report: PermissionsReport, scope: Scope) {
  if (scope === 'app') return report.app;
  return report.project ?? { mode: null, rules: [], approvals_reviewer: null };
}

/**
 * What the chat agent may do without asking (plan D1′): the mode, the allow / ask / deny rules, who
 * answers approval requests, and each tool's resulting decision. Background roles keep their fixed
 * tool sets whatever this says. Saved through `PATCH /workspaces/{ws}/config` (this project) or
 * `PATCH /config` (all projects); the server refuses a rule naming an unknown tool.
 */
export function PermissionsSettings({ ws }: { ws: WorkspaceId }) {
  const { t, label } = useT();
  const report = usePermissions(ws);
  const patchProject = usePatchConfig(ws);
  const patchApp = usePatchAppConfig();
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  const [scope, setScope] = useState<Scope>('project');
  const modeId = useId();
  const reviewerId = useId();
  const title = t('web.settings.permissions.title');

  if (report.isPending) return <Section id="settings-permissions" title={title}><Loading /></Section>;
  if (report.isError)
    return (
      <Section id="settings-permissions" title={title}>
        <ErrorState error={report.error} onRetry={() => void report.refetch()} />
      </Section>
    );
  const data = report.data;
  const at = settingsAt(data, scope);
  const effective = data.effective;
  // project permissions are written to orange.toml (refused read-only); app ones to ~/.orange/config.toml
  const writeBlocked = readOnly && scope === 'project';

  const save = (permissions: Partial<{ project_may_relax: boolean; mode: PermissionMode | null; rules: PermissionRule[]; approvals_reviewer: ApprovalsReviewer | null }>) => {
    if (writeBlocked) return;
    const callbacks = {
      onSuccess: () => {
        toast.push({ kind: 'success', message: t('web.settings.saved') });
        void report.refetch();
      },
      onError: (err: unknown) => toast.push({ kind: 'error', message: errorText(err) }),
    };
    if (scope === 'app') patchApp.mutate({ permissions: permissions as never }, callbacks);
    else patchProject.mutate({ permissions: permissions as never }, callbacks);
  };
  const busy = patchApp.isPending || patchProject.isPending;
  const inherit = scope === 'project';

  return (
    <Section id="settings-permissions" title={title}>
      <p className="muted mb-3 text-sm">{t('web.settings.permissions.intro')}</p>
      <div role="radiogroup" aria-label={t('web.settings.permissions.scope')} className="mb-3 flex gap-3 text-sm">
        {(['project', 'app'] as const).map((s) => (
          <label key={s} className="flex items-center gap-1.5">
            <input type="radio" name="permissions-scope" checked={scope === s} onChange={() => setScope(s)} />
            {t(`web.settings.permissions.scope_${s}`)}
          </label>
        ))}
      </div>

      {scope === 'app' && (
        <label className="mb-3 block text-sm">
          <input type="checkbox" className="mr-2" checked={data.project_may_relax} disabled={busy}
            onChange={(e) => save({ project_may_relax: e.target.checked })} />
          {t('web.settings.permissions.project_may_relax')}
          <span className="muted block text-xs">{t('web.settings.permissions.project_may_relax_hint')}</span>
        </label>
      )}
      {data.ignored_project_settings.length > 0 && (
        <div className="mb-3 text-sm" role="status" data-testid="ignored-permissions">
          <p>{t('privacy.permissions.ignored')}</p>
          <ul className="ml-5 list-disc">
            {data.ignored_project_settings.map((item, index) => (
              <li key={index}>
                {item.kind === 'rule' ? <RuleText rule={item.rule} target={item.rule.tool} /> :
                  item.kind === 'mode' ? t(`web.settings.permissions.mode.${item.value}`) : t(`web.settings.permissions.reviewer.${item.value}`)}
              </li>
            ))}
          </ul>
        </div>
      )}
      {data.problems.length > 0 && (
        <p role="alert" className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.danger}`}>
          {t('web.settings.permissions.problems', { tools: data.problems.join(', ') })}
        </p>
      )}

      <div className="grid gap-x-4 sm:grid-cols-2">
        <Field label={t('web.settings.permissions.mode')} htmlFor={modeId} hint={t(`web.settings.permissions.mode_help.${at.mode ?? effective.mode}`)}>
          <select
            id={modeId}
            className="input"
            value={at.mode ?? ''}
            disabled={busy || writeBlocked}
            title={writeBlocked ? hint : undefined}
            onChange={(e) => save({ mode: (e.target.value || null) as PermissionMode | null })}
          >
            {inherit && <option value="">{t('web.settings.permissions.inherit', { value: t(`web.settings.permissions.mode.${data.app.mode}`) })}</option>}
            {PERMISSION_MODES.map((m) => (
              <option key={m} value={m}>
                {t(`web.settings.permissions.mode.${m}`)}
              </option>
            ))}
          </select>
        </Field>
        <Field label={t('web.settings.permissions.reviewer')} htmlFor={reviewerId} hint={t('web.settings.permissions.reviewer_hint')}>
          <select
            id={reviewerId}
            className="input"
            value={at.approvals_reviewer ?? ''}
            disabled={busy || writeBlocked}
            title={writeBlocked ? hint : undefined}
            onChange={(e) => save({ approvals_reviewer: (e.target.value || null) as ApprovalsReviewer | null })}
          >
            {inherit && (
              <option value="">{t('web.settings.permissions.inherit', { value: t(`web.settings.permissions.reviewer.${data.app.approvals_reviewer}`) })}</option>
            )}
            {(['user', 'auto_review'] as const).map((r) => (
              <option key={r} value={r}>
                {t(`web.settings.permissions.reviewer.${r}`)}
              </option>
            ))}
          </select>
        </Field>
      </div>
      {effective.approvals_reviewer === 'auto_review' && !data.reviewer_routed && (
        <p className="mb-3 text-sm text-amber-700 dark:text-amber-300">{t('web.settings.permissions.reviewer_not_routed')}</p>
      )}

      <RulesEditor
        rules={at.rules}
        inherited={inherit ? data.app.rules : []}
        tools={data.tools.map((x) => x.name)}
        groups={[...new Set(data.tools.map((x) => x.group))]}
        busy={busy}
        blocked={writeBlocked}
        hint={hint}
        onSave={(rules) => save({ rules })}
      />

      <h3 className="mt-6 mb-2 border-t border-stone-200/80 pt-4 font-sans text-sm font-semibold dark:border-stone-800">{t('web.settings.permissions.tools', { mode: t(`web.settings.permissions.mode.${effective.mode}`) })}</h3>
      <div className="orange-scrollbar overflow-x-auto">
        <table className="data-table min-w-[560px]" data-testid="permission-tools">
          <thead>
            <tr>
              <th scope="col">{t('web.settings.permissions.col.tool')}</th>
              <th scope="col">{t('web.settings.permissions.col.kind')}</th>
              <th scope="col">{t('web.settings.permissions.col.decision')}</th>
            </tr>
          </thead>
          <tbody>
            {data.tools.map((row) => (
              <tr key={row.name}>
                <th scope="row" className="text-sm font-medium">
                  {label(`capabilities.tool.${row.name}`)}
                  <span className="muted ml-1 font-mono text-xs font-normal">{row.name}</span>
                </th>
                <td className="text-xs">{t(`web.settings.permissions.kind.${row.side_effects ? row.action : 'read'}`)}</td>
                <td>
                  <Badge tone={DECISION_TONE[row.decision]}>{t(`web.settings.permissions.action.${row.decision}`)}</Badge>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </Section>
  );
}

function RulesEditor({
  rules,
  inherited,
  tools,
  groups,
  busy,
  blocked,
  hint,
  onSave,
}: {
  rules: PermissionRule[];
  inherited: PermissionRule[];
  tools: string[];
  groups: string[];
  busy: boolean;
  blocked?: boolean;
  hint?: string;
  onSave: (rules: PermissionRule[]) => void;
}) {
  const { t } = useT();
  const [form, setForm] = useState<PermissionRule>({ tool: '*', resource: '*', action: 'ask' });
  const toolId = useId();
  const resourceId = useId();
  const actionId = useId();
  const target = (tool: string) =>
    tool === '*' ? t('web.settings.permissions.all_tools') : tool.startsWith('group:') ? t('web.settings.permissions.group', { group: tool.slice(6) }) : tool;

  const add = (e: FormEvent) => {
    e.preventDefault();
    if (blocked) return;
    onSave([...rules, { ...form, resource: form.resource.trim() || '*' }]);
  };

  return (
    <div className="mt-5 border-t border-stone-200/80 pt-4 dark:border-stone-800" data-testid="permission-rules">
      <h3 className="mb-1 font-sans text-sm font-semibold">{t('web.settings.permissions.rules')}</h3>
      <p className="muted mb-2 text-xs">{t('web.settings.permissions.rules_hint')}</p>
      {rules.length === 0 && inherited.length === 0 ? (
        <p className="muted mb-2 text-sm">{t('web.settings.permissions.no_rules')}</p>
      ) : (
        <ul className="mb-2 text-sm">
          {inherited.map((r, i) => (
            <li key={`app-${i}`} className="muted flex items-center gap-2 py-0.5">
              <Badge>{t('web.settings.permissions.from_app')}</Badge>
              <RuleText rule={r} target={target(r.tool)} />
            </li>
          ))}
          {rules.map((r, i) => (
            <li key={`own-${i}`} className="flex items-center gap-2 py-0.5">
              <RuleText rule={r} target={target(r.tool)} />
              <button
                type="button"
                className="btn btn-sm ml-auto"
                disabled={busy || blocked}
                title={blocked ? hint : undefined}
                aria-label={t('web.settings.permissions.remove_rule', { n: i + 1 })}
                onClick={() => onSave(rules.filter((_, j) => j !== i))}
              >
                {t('common.delete')}
              </button>
            </li>
          ))}
        </ul>
      )}
      <form onSubmit={add} className="grid items-start gap-x-3 sm:grid-cols-[1fr_1fr_1fr_auto]">
        <Field label={t('web.settings.permissions.col.tool')} htmlFor={toolId}>
          <select id={toolId} className="input" value={form.tool} onChange={(e) => setForm({ ...form, tool: e.target.value })}>
            <option value="*">{t('web.settings.permissions.all_tools')}</option>
            {groups.map((g) => (
              <option key={g} value={`group:${g}`}>
                {t('web.settings.permissions.group', { group: g })}
              </option>
            ))}
            {tools.map((name) => (
              <option key={name} value={name}>
                {name}
              </option>
            ))}
          </select>
        </Field>
        <Field label={t('web.settings.permissions.col.resource')} htmlFor={resourceId} hint={t('web.settings.permissions.resource_hint')}>
          <input id={resourceId} className="input font-mono" value={form.resource} spellCheck={false} maxLength={200} onChange={(e) => setForm({ ...form, resource: e.target.value })} />
        </Field>
        <Field label={t('web.settings.permissions.col.action')} htmlFor={actionId}>
          <select id={actionId} className="input" value={form.action} onChange={(e) => setForm({ ...form, action: e.target.value as PermissionAction })}>
            {ACTIONS.map((a) => (
              <option key={a} value={a}>
                {t(`web.settings.permissions.action.${a}`)}
              </option>
            ))}
          </select>
        </Field>
        <button type="submit" className="btn btn-primary mb-3 sm:mt-[1.375rem]" disabled={busy || blocked} title={blocked ? hint : undefined}>
          {t('web.settings.permissions.add_rule')}
        </button>
      </form>
    </div>
  );
}

function RuleText({ rule, target }: { rule: PermissionRule; target: string }) {
  const { t } = useT();
  return (
    <span>
      <Badge tone={DECISION_TONE[rule.action]}>{t(`web.settings.permissions.action.${rule.action}`)}</Badge>{' '}
      {t('web.settings.permissions.rule_text', { target, resource: rule.resource })}
    </span>
  );
}
