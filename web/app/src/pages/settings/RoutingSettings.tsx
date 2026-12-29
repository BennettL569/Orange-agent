import { Fragment, useEffect, useId, useMemo, useState } from 'react';
import type { ModelInfo, ModelRouting, PutRoutingRequest, RoleRouting, RouteWarning, RoutingScope, WorkspaceId } from '@orange/sdk';
import { useModels, useProviders, usePutRouting, useRouting } from '../../api/hooks';
import { useReadOnly } from '../../api/useReadOnly';
import { useToast } from '../../components/Toasts';
import { Badge, ErrorState, Loading, Section, TONE_CLASSES, detailValues, useErrorText } from '../../components/ui';
import { useT } from '../../i18n/useT';
import { LOCAL_PROVIDER, ModelSelect, modelsForKind } from './ModelSelect';
import { isCustomProvider } from './providerUtils';

/**
 * Model routing (plan §5.7, §5.9): the model each role uses at the project or app scope. Panel roles
 * (judge, review_panel) are edited as a panel (the sizes come from `panel_rule`); every other role has a single
 * model and an editable ordered fallback list. Routing notes (pinning, dropped fallbacks, an ignored
 * single model, invalid panels, unknown prices) are shown per role; an alias warns after saving, never before.
 */
export function RoutingSettings({
  ws,
  onOpenProviderPrices,
}: {
  ws: WorkspaceId;
  onOpenProviderPrices?: (providerId: string) => void;
}) {
  const { t, label, roleLabel, tryT } = useT();
  const [scope, setScope] = useState<RoutingScope>('project');
  const routing = useRouting(ws);
  const models = useModels();
  const providerList = useProviders();
  const put = usePutRouting(ws);
  const { readOnly, hint } = useReadOnly(ws);
  const toast = useToast();
  const errorText = useErrorText();
  // project routing is written to orange.toml (refused read-only); app routing to ~/.orange/config.toml
  const writeBlocked = readOnly && scope === 'project';

  const providerLabels = useMemo(() => {
    const map: Record<string, string> = {};
    for (const p of providerList.data ?? []) {
      if (p.id !== LOCAL_PROVIDER && p.label) map[p.id] = p.label;
    }
    for (const p of routing.data?.providers ?? []) {
      if (p.id !== LOCAL_PROVIDER && p.label) map[p.id] = p.label;
    }
    return map;
  }, [providerList.data, routing.data?.providers]);

  const hasCustomProviders = useMemo(
    () => (routing.data?.providers ?? providerList.data ?? []).some(isCustomProvider),
    [routing.data?.providers, providerList.data],
  );

  const valueAt = (r: RoleRouting): string => {
    const scoped = scope === 'app' ? r.app : r.project;
    if (scoped !== undefined) return scoped ?? '';
    return r.source === scope ? (r.model ?? '') : '';
  };

  const afterSave = (next: ModelRouting, role: string) => {
    toast.push({ kind: 'success', message: t('web.settings.routing.saved', { role: roleLabel(role) }) });
    const row = next.roles.find((x) => x.role === role);
    const unpinned = row?.warnings?.find((w) => w.code === 'models.pin.unpinned');
    if (unpinned) {
      toast.push({ kind: 'warning', message: tryT(unpinned.code, detailValues(unpinned.details)) ?? unpinned.code });
    }
  };
  const save = (body: PutRoutingRequest, role: string) => {
    if (body.scope === 'project' && readOnly) return;
    put.mutate(body, {
      onSuccess: (next) => afterSave(next, role),
      onError: (err) => toast.push({ kind: 'error', message: errorText(err) }),
    });
  };
  const change = (role: string, model: string) =>
    save({ scope, workspace: scope === 'project' ? ws : undefined, roles: { [role]: model || null } }, role);

  const providers = [...(routing.data?.providers ?? []).filter((p) => p.enabled).map((p) => p.id), LOCAL_PROVIDER];

  return (
    <Section
      id="settings-routing"
      title={t('web.settings.routing.title')}
      actions={
        <div className="inline-flex rounded-md border border-stone-300 bg-white p-0.5 text-sm dark:border-stone-700 dark:bg-stone-950" role="radiogroup" aria-label={t('web.settings.routing.scope')}>
          {(['project', 'app'] as RoutingScope[]).map((s) => (
            <button
              key={s}
              type="button"
              role="radio"
              aria-checked={scope === s}
              className={`rounded px-3 py-1 transition-colors ${scope === s ? 'bg-stone-800 font-medium text-white dark:bg-stone-200 dark:text-stone-900' : 'hover:bg-stone-100 dark:hover:bg-stone-800'}`}
              onClick={() => setScope(s)}
            >
              {t(`web.settings.routing.scope_${s}`)}
            </button>
          ))}
        </div>
      }
    >
      <p className="muted mb-3 text-sm">{t(`web.settings.routing.scope_${scope}_hint`)}</p>
      {routing.data?.demo && (
        <p role="note" className={`mb-3 rounded-md border px-3 py-2 text-sm ${TONE_CLASSES.info}`} data-testid="routing-demo">
          {t('web.settings.routing.demo_notice')}
        </p>
      )}
      {routing.isPending ? (
        <Loading />
      ) : routing.isError ? (
        <ErrorState error={routing.error} onRetry={() => void routing.refetch()} />
      ) : (
        <div className="orange-scrollbar overflow-x-auto">
          <table className="data-table min-w-[700px]">
            <thead>
              <tr>
                <th scope="col">{t('web.settings.routing.role')}</th>
                <th scope="col">{t('web.settings.routing.model_at', { scope: t(`web.settings.routing.scope_${scope}`) })}</th>
                <th scope="col">{t('web.settings.routing.effective')}</th>
                <th scope="col">{t('web.settings.routing.fallbacks')}</th>
              </tr>
            </thead>
            <tbody>
              {routing.data.roles.map((r) => {
                const isPanel = r.panel != null;
                const notes = (r.warnings ?? []).filter((w) => w.code !== 'models.pin.exact');
                return (
                  <Fragment key={r.role}>
                    <tr>
                      <th scope="row" className="font-medium">
                        {roleLabel(r.role)}
                        <div className="muted font-mono text-xs font-normal">{r.role}</div>
                        {(r.kind === 'embedding' || r.kind === 'reranking') && (
                          <p className="muted mt-1 max-w-xs text-xs font-normal" data-testid={`route-hint-${r.role}`}>
                            {t(`web.settings.routing.kind_${r.kind}`)}
                          </p>
                        )}
                      </th>
                      <td>
                        {isPanel ? (
                          <PanelEditor
                            r={r}
                            scope={scope}
                            ws={ws}
                            models={models.data ?? []}
                            providers={providers}
                            providerLabels={providerLabels}
                            hasCustomProviders={hasCustomProviders}
                            save={save}
                            pending={put.isPending}
                            blocked={writeBlocked}
                            hint={hint}
                          />
                        ) : (
                          <ModelSelect
                            id={`route-${r.role}`}
                            label={t('web.settings.routing.select_aria', { role: roleLabel(r.role) })}
                            value={valueAt(r)}
                            models={modelsForKind(models.data ?? [], r.kind)}
                            providers={providers}
                            providerLabels={providerLabels}
                            disabled={put.isPending || writeBlocked}
                            title={writeBlocked ? hint : undefined}
                            onChange={(m) => change(r.role, m)}
                            inheritLabel={scope === 'project' ? t('web.settings.routing.inherit_app') : t('web.settings.routing.unset')}
                            otherFor={
                              r.kind === 'embedding' || r.kind === 'reranking' || hasCustomProviders ? roleLabel(r.role) : undefined
                            }
                          />
                        )}
                      </td>
                      <td className="text-xs">
                        {r.model ? <span className="font-mono break-all">{r.model}</span> : <span className="muted">—</span>}
                        <div className="mt-1">
                          <Badge tone={r.source === 'unset' ? 'warning' : 'neutral'}>{label(`models.source.${r.source}`)}</Badge>
                        </div>
                      </td>
                      <td className="font-mono text-xs">
                        {isPanel ? (
                          r.fallbacks.length ? r.fallbacks.join(', ') : <span className="muted">—</span>
                        ) : (
                          <FallbackEditor
                            r={r}
                            scope={scope}
                            ws={ws}
                            models={models.data ?? []}
                            providers={providers}
                            providerLabels={providerLabels}
                            hasCustomProviders={hasCustomProviders}
                            save={save}
                            pending={put.isPending}
                            blocked={writeBlocked}
                            hint={hint}
                          />
                        )}
                      </td>
                    </tr>
                    {notes.length > 0 && (
                      <tr>
                        <td colSpan={4} className="pt-0">
                          <RoleWarnings
                            role={r.role}
                            warnings={notes}
                            providerLabels={providerLabels}
                            onOpenProviderPrices={onOpenProviderPrices}
                          />
                        </td>
                      </tr>
                    )}
                  </Fragment>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </Section>
  );
}

/** Per-role routing notes (Part B): `models.pin.resolved` is informational, everything else a warning. */
function RoleWarnings({
  role,
  warnings,
  providerLabels,
  onOpenProviderPrices,
}: {
  role: string;
  warnings: RouteWarning[];
  providerLabels: Record<string, string>;
  onOpenProviderPrices?: (providerId: string) => void;
}) {
  const { t, tryT, roleLabel } = useT();
  return (
    <ul
      aria-label={t('web.settings.routing.notes_aria', { role: roleLabel(role) })}
      className="grid gap-1 pb-2"
      data-testid={`route-warnings-${role}`}
    >
      {warnings.map((w, i) => {
        const providerId =
          w.code === 'models.warning.price_unknown'
            ? typeof w.details?.provider === 'string'
              ? w.details.provider
              : (w.ref?.split(':')[0] ?? null)
            : null;
        const providerName = providerId ? providerLabels[providerId] : undefined;
        return (
          <li
            key={`${w.code}-${i}`}
            className={`rounded-md border px-2 py-1 text-xs ${w.code === 'models.pin.resolved' ? TONE_CLASSES.info : TONE_CLASSES.warning}`}
          >
            <span>{tryT(w.code, detailValues(w.details)) ?? w.code}</span>
            {providerId && (
              <a
                href={`#provider-${providerId}`}
                className="ml-2 inline-block font-medium underline"
                onClick={() => onOpenProviderPrices?.(providerId)}
              >
                {providerName
                  ? t('web.settings.routing.set_price_link', { provider: providerName })
                  : t('web.settings.routing.set_price_link_generic')}
              </a>
            )}
          </li>
        );
      })}
    </ul>
  );
}

type EditorProps = {
  r: RoleRouting;
  scope: RoutingScope;
  ws: WorkspaceId;
  models: ModelInfo[];
  providers: string[];
  providerLabels: Record<string, string>;
  hasCustomProviders: boolean;
  save: (body: PutRoutingRequest, role: string) => void;
  pending: boolean;
  /** Project-scope writes refused (read-only workspace): Save / Clear disabled with the hint. */
  blocked?: boolean;
  hint?: string;
};

/** The judge panel editor: an ordered member list, a live size / family check, Save and Clear. */
function PanelEditor({ r, scope, ws, models, providers, providerLabels, save, pending, blocked, hint }: EditorProps) {
  const { t, roleLabel } = useT();
  const stored = r.panel?.[scope] ?? [];
  const storedKey = JSON.stringify(stored);
  const [members, setMembers] = useState<string[]>(stored);
  useEffect(() => {
    setMembers(JSON.parse(storedKey) as string[]);
  }, [storedKey]);
  const addId = useId();
  const familyOf = (ref: string) => models.find((m) => m.id === ref)?.family ?? null;
  const families = new Set(members.map(familyOf).filter((f): f is string => Boolean(f)));
  const rule = r.panel_rule ?? { min_size: 3, min_families: 2 };
  const valid = members.length >= rule.min_size && families.size >= rule.min_families;
  const unchanged = JSON.stringify(members) === storedKey;
  const legacy = scope === 'app' ? r.app : r.project;
  const panelBody = (panels: Record<string, string[] | null>): PutRoutingRequest => ({
    scope,
    workspace: scope === 'project' ? ws : undefined,
    roles: {},
    panels,
  });

  return (
    <div className="grid min-w-56 gap-2" data-testid={`panel-editor-${r.role}`}>
      {members.length === 0 ? (
        <p className="muted text-xs">{t('web.settings.routing.panel_empty', { ...rule, role: roleLabel(r.role) })}</p>
      ) : (
        <ul className="grid gap-1">
          {members.map((m) => (
            <li key={m} className="flex items-center justify-between gap-2 font-mono text-xs">
              <span>{m}</span>
              <button
                type="button"
                className="btn btn-ghost btn-sm"
                aria-label={t('web.settings.routing.panel_remove_aria', { model: m, role: roleLabel(r.role) })}
                disabled={pending}
                onClick={() => setMembers(members.filter((x) => x !== m))}
              >
                <span aria-hidden="true">✕</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <ModelSelect
        id={addId}
        label={t('web.settings.routing.panel_add_aria', { role: roleLabel(r.role) })}
        value=""
        models={modelsForKind(models, 'chat')}
        providers={providers}
        providerLabels={providerLabels}
        disabled={pending}
        onChange={(m) => {
          if (m && !members.includes(m)) setMembers([...members, m]);
        }}
        inheritLabel={t('web.settings.routing.panel_add_placeholder')}
        otherFor={roleLabel(r.role)}
      />
      <p
        role="status"
        className={`rounded-md border px-2 py-1 text-xs ${valid ? TONE_CLASSES.neutral : TONE_CLASSES.warning}`}
        data-testid={`panel-check-${r.role}`}
      >
        {t('web.settings.routing.panel_check', { count: members.length, families: families.size, ...rule })}
      </p>
      <div className="flex flex-wrap gap-2">
        <button
          type="button"
          className="btn btn-sm btn-primary"
          aria-label={t('web.settings.routing.panel_save_aria', { role: roleLabel(r.role) })}
          disabled={!valid || unchanged || pending || blocked}
          title={blocked ? hint : undefined}
          onClick={() => save(panelBody({ [r.role]: members }), r.role)}
        >
          {t('web.settings.routing.panel_save', { role: roleLabel(r.role) })}
        </button>
        <button
          type="button"
          className="btn btn-sm"
          aria-label={t('web.settings.routing.panel_clear_aria', { role: roleLabel(r.role) })}
          disabled={pending || stored.length === 0 || blocked}
          title={blocked ? hint : undefined}
          onClick={() => save(panelBody({ [r.role]: null }), r.role)}
        >
          {t('web.settings.routing.panel_clear')}
        </button>
      </div>
      {scope === 'project' && <p className="muted text-xs">{t('web.settings.routing.panel_clear_hint', { role: roleLabel(r.role) })}</p>}
      {legacy && (
        <p className={`rounded-md border px-2 py-1 text-xs ${TONE_CLASSES.warning}`} data-testid={`panel-legacy-${r.role}`}>
          {t('web.settings.routing.panel_legacy_note', { model: legacy, role: roleLabel(r.role) })}{' '}
          <button
            type="button"
            className="btn btn-sm"
            aria-label={t('web.settings.routing.panel_legacy_remove_aria', { role: roleLabel(r.role) })}
            disabled={pending || blocked}
            title={blocked ? hint : undefined}
            onClick={() => save({ scope, workspace: scope === 'project' ? ws : undefined, roles: { [r.role]: null } }, r.role)}
          >
            {t('web.settings.routing.panel_legacy_remove')}
          </button>
        </p>
      )}
    </div>
  );
}

/** The editable fallback list of a non-panel role: the effective list, then an inline editor on demand. */
function FallbackEditor({ r, scope, ws, models, providers, providerLabels, hasCustomProviders, save, pending, blocked, hint }: EditorProps) {
  const { t, roleLabel } = useT();
  const [open, setOpen] = useState(false);
  const stored = r.fallbacks_at?.[scope] ?? [];
  const storedKey = JSON.stringify(stored);
  const [list, setList] = useState<string[]>(stored);
  useEffect(() => {
    setList(JSON.parse(storedKey) as string[]);
  }, [storedKey]);
  const addId = useId();
  const move = (i: number, delta: -1 | 1) => {
    const next = [...list];
    const [item] = next.splice(i, 1);
    next.splice(i + delta, 0, item!);
    setList(next);
  };
  const unchanged = JSON.stringify(list) === storedKey;
  const fromOther = r.fallback_source && r.fallback_source !== 'unset' && r.fallback_source !== scope;
  const fallbackBody = (fallbacks: Record<string, string[] | null>): PutRoutingRequest => ({
    scope,
    workspace: scope === 'project' ? ws : undefined,
    roles: {},
    fallbacks,
  });

  return (
    <div className="grid gap-1.5">
      <div>{r.fallbacks.length ? r.fallbacks.join(', ') : <span className="muted">—</span>}</div>
      {fromOther && <Badge>{t(`web.settings.routing.fallback_from_${r.fallback_source}`)}</Badge>}
      <button type="button" className="btn btn-sm" aria-label={t('web.settings.routing.fallback_edit_aria', { role: roleLabel(r.role) })} aria-expanded={open} disabled={pending} onClick={() => setOpen((o) => !o)}>
        {t('web.settings.routing.fallback_edit')}
      </button>
      {open && (
        <div className="grid gap-2 rounded-md border border-stone-200 p-2 dark:border-stone-700" data-testid={`fallback-editor-${r.role}`}>
          {list.length === 0 ? (
            <p className="muted text-xs">{t('web.settings.routing.fallback_empty')}</p>
          ) : (
            <ul className="grid gap-1">
              {list.map((m, i) => (
                <li key={m} className="flex items-center justify-between gap-1 text-xs">
                  <span>
                    {m}
                    {(m === r.model || m === (r.project ?? r.app)) && (
                      <span className="muted ml-1">({t('web.settings.routing.fallback_same_as_primary')})</span>
                    )}
                  </span>
                  <span className="flex gap-0.5">
                    <button type="button" className="btn btn-ghost btn-sm" aria-label={t('web.settings.routing.fallback_up_aria', { model: m })} disabled={pending || i === 0} onClick={() => move(i, -1)}>
                      <span aria-hidden="true">↑</span>
                    </button>
                    <button type="button" className="btn btn-ghost btn-sm" aria-label={t('web.settings.routing.fallback_down_aria', { model: m })} disabled={pending || i === list.length - 1} onClick={() => move(i, 1)}>
                      <span aria-hidden="true">↓</span>
                    </button>
                    <button type="button" className="btn btn-ghost btn-sm" aria-label={t('web.settings.routing.fallback_remove_aria', { model: m, role: roleLabel(r.role) })} disabled={pending} onClick={() => setList(list.filter((x) => x !== m))}>
                      <span aria-hidden="true">✕</span>
                    </button>
                  </span>
                </li>
              ))}
            </ul>
          )}
          <ModelSelect
            id={addId}
            label={t('web.settings.routing.fallback_add_aria', { role: roleLabel(r.role) })}
            value=""
            models={modelsForKind(models, r.kind)}
            providers={providers}
            providerLabels={providerLabels}
            disabled={pending}
            onChange={(m) => {
              if (m && !list.includes(m)) setList([...list, m]);
            }}
            inheritLabel={t('web.settings.routing.fallback_add_placeholder')}
            otherFor={r.kind === 'embedding' || r.kind === 'reranking' || hasCustomProviders ? roleLabel(r.role) : undefined}
          />
          <div className="flex flex-wrap gap-2">
            <button type="button" className="btn btn-sm btn-primary" aria-label={t('web.settings.routing.fallback_save_aria', { role: roleLabel(r.role) })} disabled={unchanged || pending || blocked} title={blocked ? hint : undefined} onClick={() => save(fallbackBody({ [r.role]: list }), r.role)}>
              {t('web.settings.routing.fallback_save')}
            </button>
            <button type="button" className="btn btn-sm" aria-label={t('web.settings.routing.fallback_clear_aria', { role: roleLabel(r.role) })} disabled={pending || stored.length === 0 || blocked} title={blocked ? hint : undefined} onClick={() => save(fallbackBody({ [r.role]: null }), r.role)}>
              {t('web.settings.routing.fallback_clear')}
            </button>
          </div>
          {scope === 'project' && <p className="muted text-xs">{t('web.settings.routing.fallback_clear_hint')}</p>}
        </div>
      )}
    </div>
  );
}
